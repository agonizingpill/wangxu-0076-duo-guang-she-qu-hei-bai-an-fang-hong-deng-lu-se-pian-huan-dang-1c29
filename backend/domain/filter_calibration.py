"""Queue evidence-specific inference and atomically release the observed filter."""
from decimal import Decimal

from core.errors import DomainError
from core.jobs import enqueue
from domain import model_versions
from domain.exposure_trials import editable
from domain.installation import fit_candidate
from domain.photometric_evidence import latest_exposure,latest_meter,references
from domain.principal_response import assess_with,fingerprint



def queue(conn,code):
    trial,_=editable(conn,code)
    version=model_versions.require_enabled(conn,trial["paper_class"])
    reading=latest_meter(conn,code)
    if not reading:
        raise DomainError(409,"Take a photometer reading before estimating fog")
    job=enqueue(conn,"model_darkroom_fog",{"trial":code,"meter":reading["id"],"model_version":version["id"]})
    conn.execute("INSERT INTO prediction_dispatches(job_id,paper_class,model_version) VALUES(%s,%s,%s)",
                 (job["id"],trial["paper_class"],version["id"]))
    return job


def model(conn,code,meter,version_id):
    record,_=editable(conn,code)
    version=conn.execute("SELECT * FROM model_versions WHERE id=%s",(version_id,)).fetchone()
    if version is None:
        raise DomainError(409,"The fog model pinned to this prediction no longer exists")
    reading=latest_meter(conn,code)
    if reading["id"] != meter:
        raise DomainError(409,"A newer photometer reading supersedes the queued exposure")
    training=references(conn,record["paper_class"])
    return {"trial":code,"photometer":meter,"paper_class":record["paper_class"],
            "model_version":version["id"],"model_label":version["label"],
            **assess_with(training,reading,version["method"])}


def sign(conn,code,form,actor):
    trial,station=editable(conn,code)
    if form.fitted_serial != trial["candidate_serial"]:
        raise DomainError(409,"Fitted serial does not match the evaluated candidate")
    fit_candidate(conn,station,form.fitted_serial)
    task=conn.execute("SELECT kind,status,result FROM jobs WHERE id=%s",(form.job_id,)).fetchone()
    meter=latest_meter(conn,code)
    if not task or task["status"]!="succeeded" or task["kind"]!="model_darkroom_fog" or meter is None:
        raise DomainError(409,"A completed photometric prediction is required")
    estimate=task["result"]
    if (estimate["trial"],estimate["photometer"],estimate["finding"]) != (code,meter["id"],"ready"):
        raise DomainError(409,"Current filter and paper did not clear the predicted fog threshold")
    dispatch=conn.execute("SELECT model_version FROM prediction_dispatches WHERE job_id=%s",
                          (form.job_id,)).fetchone()
    if not dispatch or dispatch["model_version"] != estimate["model_version"]:
        raise DomainError(409,"Prediction was not dispatched under a tracked fog model")
    if estimate["training_sha256"] != fingerprint(references(conn,trial["paper_class"])):
        raise DomainError(409,"Paper reference evidence changed since prediction")
    witness=latest_exposure(conn,code)
    if not witness or witness["id"]!=form.exposure or witness["meter_run"]!=meter["id"]:
        raise DomainError(409,"A current exposed and unexposed pair witnessed in this room must be recorded")
    if witness["inspected_by"]==actor:
        raise DomainError(409,"Independent exposure witness and release signature required")
    observed=witness["exposed_density"]-witness["control_density"]
    if not Decimal("-.010")<=observed<=Decimal(".050"):
        raise DomainError(409,"Physical coupon shows excessive fog or reversed controls")
    result=conn.execute(
        """
        INSERT INTO filter_releases(trial,job_id,exposure,seating_ref,signed_by)
        VALUES(%s,%s,%s,%s,%s) RETURNING *
        """,(code,form.job_id,form.exposure,form.seating_ref,actor),
    ).fetchone()
    conn.execute("UPDATE installed_filters SET serial=%s WHERE room=%s",(form.fitted_serial,trial["room"]))
    return {**result,"installed_serial":form.fitted_serial,"observed_fog":float(observed)}


def release(conn,code):
    return conn.execute("SELECT * FROM filter_releases WHERE trial=%s",(code,)).fetchone()
