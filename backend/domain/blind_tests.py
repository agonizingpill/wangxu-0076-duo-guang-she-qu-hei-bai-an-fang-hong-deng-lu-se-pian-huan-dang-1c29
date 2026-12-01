"""Run per-paper blind tests and gate fog model activation on their outcome."""
from psycopg.types.json import Jsonb

from core.errors import DomainError
from domain import model_versions
from domain.principal_response import READY_FOG, fit, fingerprint, predict_holdout


def _training(conn,test):
    rows=references_by_refs(conn,test["paper_class"],test["training_sample_refs"])
    if fingerprint(rows) != test["training_sha256"]:
        raise DomainError(409,"Training reference evidence changed since the blind test was opened")
    return rows


def references_by_refs(conn,paper_class,refs):
    rows=conn.execute(
        "SELECT * FROM photometry_reference WHERE paper_class=%s AND sample_ref=ANY(%s) ORDER BY sample_ref",
        (paper_class,list(refs)),
    ).fetchall()
    if len(rows) != len(set(refs)):
        raise DomainError(409,"Every training sample must be an existing reference in this paper class")
    return rows


def _strips(conn,code):
    return conn.execute("SELECT * FROM blind_test_strips WHERE test=%s ORDER BY position",(code,)).fetchall()


def open_test(conn,form,actor):
    baseline=conn.execute("SELECT * FROM model_versions WHERE id=%s",(form.baseline_version,)).fetchone()
    candidate=conn.execute("SELECT * FROM model_versions WHERE id=%s",(form.candidate_version,)).fetchone()
    if not baseline or baseline["paper_class"] != form.paper_class or baseline["status"] != "enabled":
        raise DomainError(409,"Baseline must be the enabled fog model of the same paper class")
    if not candidate or candidate["paper_class"] != form.paper_class or candidate["status"] != "draft":
        raise DomainError(409,"Candidate must be a draft fog model of the same paper class")
    if form.baseline_version == form.candidate_version:
        raise DomainError(409,"Baseline and candidate model versions must differ")
    refs=[strip.sample_ref for strip in form.strips]
    if len(set(refs)) != len(refs):
        raise DomainError(409,"Blind test strips must be distinct pieces")
    if conn.execute("SELECT 1 FROM photometry_reference WHERE paper_class=%s AND sample_ref=ANY(%s)",
                    (form.paper_class,refs)).fetchone():
        raise DomainError(409,"Holdout strips must be new pieces outside the paper class reference pool")
    if form.training_refs is None:
        training_refs=[row["sample_ref"] for row in conn.execute(
            "SELECT sample_ref FROM photometry_reference WHERE paper_class=%s AND NOT (sample_ref=ANY(%s)) "
            "ORDER BY sample_ref",(form.paper_class,refs),
        ).fetchall()]
    else:
        if len(set(form.training_refs)) != len(form.training_refs):
            raise DomainError(409,"Training samples must be listed once each")
        training_refs=list(form.training_refs)
        if set(refs) & set(training_refs):
            raise DomainError(409,"Holdout strips must not appear in the training samples")
    training_rows=references_by_refs(conn,form.paper_class,training_refs)
    for version in (baseline,candidate):
        fit(training_rows,version["method"])
    record=conn.execute(
        """
        INSERT INTO blind_tests(code,paper_class,baseline_version,candidate_version,
                                training_sample_refs,training_sha256,opened_by)
        VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING *
        """,(form.code,form.paper_class,form.baseline_version,form.candidate_version,
             training_refs,fingerprint(training_rows),actor),
    ).fetchone()
    with conn.cursor() as cursor:
        cursor.executemany(
            """
            INSERT INTO blind_test_strips(test,position,sample_ref,paper_class,blue,green,red,minutes)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s)
            """,[(form.code,index,strip.sample_ref,form.paper_class,strip.blue,strip.green,strip.red,strip.minutes)
                 for index,strip in enumerate(form.strips,1)],
        )
    return {**record,"strips":_strips(conn,form.code)}


def read(conn,code,lock=False):
    query="SELECT * FROM blind_tests WHERE code=%s"
    if lock:
        query+=" FOR UPDATE"
    record=conn.execute(query,(code,)).fetchone()
    if not record:
        raise DomainError(404,"Blind test not found")
    return record


def _count_predictions(conn,test):
    return conn.execute(
        "SELECT count(*) AS n FROM blind_test_predictions WHERE test=%s AND model_version IN (%s,%s)",
        (test["code"],test["baseline_version"],test["candidate_version"]),
    ).fetchone()["n"]


def submit_prediction(conn,code,version_id,actor):
    test=read(conn,code,lock=True)
    if test["status"] in ("revealed","voided"):
        raise DomainError(409,"Blind test results are already sealed")
    if version_id not in (test["baseline_version"],test["candidate_version"]):
        raise DomainError(409,"Predictions are accepted only from the pinned baseline or candidate")
    existing=conn.execute("SELECT * FROM blind_test_predictions WHERE test=%s AND model_version=%s",
                          (code,version_id)).fetchone()
    if existing:
        return existing
    version=conn.execute("SELECT * FROM model_versions WHERE id=%s",(version_id,)).fetchone()
    training=_training(conn,test)
    strips=_strips(conn,code)
    predictions=predict_holdout(training,strips,version["method"])
    body=[{"position":strip["position"],"sample_ref":strip["sample_ref"],
           "predicted_fog":round(expected,6),"finding":decision}
          for strip,(expected,decision) in zip(strips,predictions)]
    record=conn.execute(
        """
        INSERT INTO blind_test_predictions(test,model_version,predictions,training_sha256,submitted_by)
        VALUES(%s,%s,%s,%s,%s) RETURNING *
        """,(code,version_id,Jsonb(body),fingerprint(training),actor),
    ).fetchone()
    if _count_predictions(conn,test)==2:
        conn.execute("UPDATE blind_tests SET status='awaiting_results' WHERE code=%s AND status='open'",(code,))
    return record


def reveal(conn,code,form,actor):
    test=read(conn,code,lock=True)
    if test["status"]=="voided":
        raise DomainError(409,"A voided blind test cannot be revealed")
    if test["status"]=="revealed":
        return stored_result(conn,code)
    if _count_predictions(conn,test)!=2:
        raise DomainError(409,"Both the baseline and candidate must submit predictions before reveal")
    strips=_strips(conn,code)
    positions={strip["position"] for strip in strips}
    readings={}
    for reading in form.readings:
        if reading.position not in positions or reading.position in readings:
            raise DomainError(409,"Measured fog must cover every blind strip exactly once")
        readings[reading.position]=reading.measured_fog
    if set(readings) != positions:
        raise DomainError(409,"Measured fog must cover every blind strip exactly once")
    with conn.cursor() as cursor:
        cursor.executemany("UPDATE blind_test_strips SET measured_fog=%s WHERE test=%s AND position=%s",
                           [(readings[position],code,position) for position in sorted(positions)])
    predicted={row["model_version"]:row["predictions"] for row in rows(conn,code)}
    baseline=_score(predicted[test["baseline_version"]],readings)
    candidate=_score(predicted[test["candidate_version"]],readings)
    activated=(candidate["missed"] < baseline["missed"]
               and candidate["false_alarms"] <= baseline["false_alarms"])
    conn.execute(
        """
        INSERT INTO blind_test_results(test,baseline_missed,baseline_false_alarms,
                                       candidate_missed,candidate_false_alarms,activated,decided_by)
        VALUES(%s,%s,%s,%s,%s,%s,%s)
        """,(code,baseline["missed"],baseline["false_alarms"],
             candidate["missed"],candidate["false_alarms"],activated,actor),
    )
    conn.execute("UPDATE blind_tests SET status='revealed',revealed_at=now() WHERE code=%s",(code,))
    return stored_result(conn,code)


def _score(predictions,readings):
    missed=false_alarms=0
    for prediction in predictions:
        over_fog=readings[prediction["position"]] > READY_FOG
        if prediction["finding"]=="ready" and over_fog:
            missed+=1
        elif prediction["finding"]=="hold" and not over_fog:
            false_alarms+=1
    return {"missed":missed,"false_alarms":false_alarms}


def rows(conn,code):
    return conn.execute("SELECT * FROM blind_test_predictions WHERE test=%s ORDER BY model_version",(code,)).fetchall()


def stored_result(conn,code):
    test=read(conn,code)
    result=conn.execute("SELECT * FROM blind_test_results WHERE test=%s",(code,)).fetchone()
    predictions=rows(conn,code) if test["status"]=="revealed" else []
    return {"test":test,"strips":_strips(conn,code),"result":result,"predictions":predictions}


def activate(conn,code,actor):
    test=read(conn,code,lock=True)
    result=conn.execute("SELECT * FROM blind_test_results WHERE test=%s FOR UPDATE",(code,)).fetchone()
    if test["status"]!="revealed" or result is None:
        raise DomainError(409,"A revealed blind test is required before enabling a fog model")
    candidate=conn.execute("SELECT * FROM model_versions WHERE id=%s FOR UPDATE",
                           (test["candidate_version"],)).fetchone()
    if candidate["status"]=="enabled" and candidate["enabled_by_test"]==code:
        return {"test":test,"result":result,"model":candidate}
    if not result["activated"]:
        raise DomainError(409,"Candidate did not reduce missed over-fog strips without adding false holds")
    baseline=model_versions.enabled(conn,test["paper_class"],lock=True)
    if baseline is None or baseline["id"] != test["baseline_version"]:
        raise DomainError(409,"Baseline model changed after this blind test; void it and retest")
    if candidate["status"]!="draft":
        raise DomainError(409,"Candidate model is no longer a draft")
    conn.execute("UPDATE model_versions SET status='retired' WHERE id=%s",(baseline["id"],))
    enabled=conn.execute(
        """
        UPDATE model_versions SET status='enabled',enabled_at=now(),enabled_by_test=%s
        WHERE id=%s RETURNING *
        """,(code,candidate["id"]),
    ).fetchone()
    return {"test":test,"result":result,"model":enabled}


def void(conn,code,reason,actor):
    test=read(conn,code,lock=True)
    if test["status"]=="voided":
        return test
    enabled=conn.execute(
        "SELECT 1 FROM model_versions WHERE paper_class=%s AND status='enabled' AND enabled_by_test=%s",
        (test["paper_class"],code),
    ).fetchone()
    if enabled:
        raise DomainError(409,"A blind test that enabled a live model cannot be voided")
    return conn.execute(
        "UPDATE blind_tests SET status='voided',voided_reason=%s,revealed_at=coalesce(revealed_at,now()) "
        "WHERE code=%s RETURNING *",(reason,code),
    ).fetchone()


def listing(conn,paper_class=None):
    if paper_class:
        return conn.execute("SELECT * FROM blind_tests WHERE paper_class=%s ORDER BY opened_at DESC,code",
                            (paper_class,)).fetchall()
    return conn.execute("SELECT * FROM blind_tests ORDER BY opened_at DESC,code").fetchall()
