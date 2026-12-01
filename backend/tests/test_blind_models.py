"""Integration tests for versioned fog models and per-paper blind tests.

Run with a disposable database::

    TEST_DATABASE_URL=postgresql://user@host/db pytest backend/tests
"""
import os
import sys
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

pytestmark = pytest.mark.skipif(
    not (os.environ.get("TEST_DATABASE_URL") or "").startswith("postgresql"),
    reason="TEST_DATABASE_URL must point at a disposable PostgreSQL database",
)


def _bootstrap():
    os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:56379/0")
    os.environ.setdefault("PROJECT_ID", "test-darkroom")
    os.environ.setdefault("JWT_SECRET", "x" * 40)
    os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]
    from core.bootstrap import migrate
    from core.db import transaction
    from core.passwords import encode_password
    from domain.seed import seed

    migrate()
    with transaction() as conn:
        for role in ("admin", "operator"):
            conn.execute(
                "INSERT INTO users(username,password,role) VALUES(%s,%s,%s) ON CONFLICT (username) DO NOTHING",
                (role, encode_password("pw"), role),
            )
        seed(conn)


@pytest.fixture(scope="module", autouse=True)
def boot():
    _bootstrap()


@pytest.fixture()
def conn():
    from core.db import transaction
    with transaction() as connection:
        yield connection
        connection.rollback()


def _clear(conn):
    for table in ("blind_test_results", "blind_test_predictions", "blind_test_strips", "blind_tests",
                  "prediction_dispatches", "photometry_reference", "jobs"):
        conn.execute(f"DELETE FROM {table}")
    conn.execute("UPDATE model_versions SET status='retired', enabled_by_test=NULL")
    for paper in ("vc_rc", "graded_fb"):
        row = conn.execute("SELECT id FROM model_versions WHERE paper_class=%s AND method='principal_component'",
                           (paper,)).fetchone()
        conn.execute("UPDATE model_versions SET status='enabled', enabled_at=now() WHERE id=%s", (row["id"],))
        draft = conn.execute("SELECT id FROM model_versions WHERE paper_class=%s AND method='direct_dose'",
                             (paper,)).fetchone()
        conn.execute("UPDATE model_versions SET status='draft', enabled_at=NULL WHERE id=%s", (draft["id"],))


def _seed_divergent(conn, paper="vc_rc", training=40, holdout=24):
    from random import Random
    rng = Random(4242)
    refs = []
    for index in range(training):
        minutes = (4, 6, 8, 10)[index % 4]
        blue = round(rng.uniform(.02, .15), 4)
        green = round(rng.uniform(0, 3.5), 4)
        red = round(rng.uniform(0, 40), 4)
        fog = round(max(0, .9 * minutes * .09 * blue + rng.uniform(-.0015, .0015)), 5)
        refs.append((f"TR-{index:03d}", paper, blue, green, red, minutes, fog))
    with conn.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO photometry_reference(sample_ref,paper_class,blue,green,red,minutes,measured_fog) "
            "VALUES(%s,%s,%s,%s,%s,%s,%s)", refs)
    strips, truth = [], {}
    for index in range(holdout):
        minutes = (4, 6, 8, 10)[index % 4]
        blue = round(rng.uniform(.055, .15), 4)
        fog = round(max(0, .9 * minutes * .09 * blue + rng.uniform(-.0015, .0015)), 5)
        strips.append({"sample_ref": f"HO-{index:03d}", "blue": blue, "green": round(rng.uniform(0, 3.5), 4),
                       "red": round(rng.uniform(0, 40), 4), "minutes": float(minutes)})
        truth[index + 1] = fog
    return strips, truth


def test_blind_test_activates_only_when_candidate_improves(conn):
    from domain import blind_tests, model_versions
    from domain.contracts import BlindTestInput, BlindStripInput, RevealInput, BlindReading

    _clear(conn)
    strips, truth = _seed_divergent(conn)
    baseline = model_versions.require_enabled(conn, "vc_rc")
    candidate = conn.execute("SELECT * FROM model_versions WHERE paper_class='vc_rc' AND method='direct_dose'").fetchone()
    form = BlindTestInput(code="BT-1", paper_class="vc_rc", baseline_version=baseline["id"],
                          candidate_version=candidate["id"],
                          strips=[BlindStripInput(**strip) for strip in strips])
    blind_tests.open_test(conn, form, "admin")
    # Reveal requires both predictions first.
    with pytest.raises(Exception):
        blind_tests.reveal(conn, "BT-1", RevealInput(readings=[BlindReading(position=p, measured_fog=f)
                                                               for p, f in truth.items()]), "admin")
    blind_tests.submit_prediction(conn, "BT-1", baseline["id"], "operator")
    blind_tests.submit_prediction(conn, "BT-1", candidate["id"], "operator")
    blind_tests.reveal(conn, "BT-1", RevealInput(readings=[BlindReading(position=p, measured_fog=f)
                                                           for p, f in truth.items()]), "admin")
    outcome = blind_tests.activate(conn, "BT-1", "admin")
    assert outcome["model"]["id"] == candidate["id"]
    assert model_versions.require_enabled(conn, "vc_rc")["id"] == candidate["id"]

    # Re-running activate is idempotent and does not re-score.
    again = blind_tests.activate(conn, "BT-1", "admin")
    assert again["model"]["id"] == candidate["id"]


def test_second_activation_for_same_class_is_rejected_after_baseline_moves(conn):
    """Two activation orders for one paper class: the first wins, the second is retested."""
    from domain import blind_tests, model_versions
    from domain.contracts import BlindTestInput, BlindStripInput, RevealInput, BlindReading

    _clear(conn)
    strips, truth = _seed_divergent(conn)
    strips_b=[{**strip, "sample_ref": strip["sample_ref"].replace("HO-", "HB-")} for strip in strips]
    baseline = model_versions.require_enabled(conn, "vc_rc")
    candidate_a = conn.execute("SELECT * FROM model_versions WHERE paper_class='vc_rc' AND method='direct_dose'").fetchone()
    conn.execute(
        "INSERT INTO model_versions(paper_class,label,method,created_by) "
        "VALUES('vc_rc','dose-direct-b','direct_dose','admin') RETURNING id")
    candidate_b = conn.execute("SELECT * FROM model_versions WHERE paper_class='vc_rc' AND label='dose-direct-b'").fetchone()

    def run(code, candidate, pieces):
        blind_tests.open_test(conn, BlindTestInput(code=code, paper_class="vc_rc",
                                                   baseline_version=baseline["id"],
                                                   candidate_version=candidate["id"],
                                                   strips=[BlindStripInput(**s) for s in pieces]), "admin")
        blind_tests.submit_prediction(conn, code, baseline["id"], "operator")
        blind_tests.submit_prediction(conn, code, candidate["id"], "operator")
        blind_tests.reveal(conn, code, RevealInput(readings=[BlindReading(position=p, measured_fog=f)
                                                             for p, f in truth.items()]), "admin")

    # Both orders are pinned against the same baseline while it is current.
    run("BT-A", candidate_a, strips)
    conn.execute("UPDATE blind_tests SET opened_at=opened_at - interval '1 minute' WHERE code='BT-A'")
    run("BT-B", candidate_b, strips_b)
    blind_tests.activate(conn, "BT-A", "admin")
    assert model_versions.require_enabled(conn, "vc_rc")["id"] == candidate_a["id"]
    with pytest.raises(Exception):
        blind_tests.activate(conn, "BT-B", "admin")


def test_holdout_cannot_enter_training_and_strips_are_distinct(conn):
    from domain import blind_tests, model_versions
    from domain.contracts import BlindTestInput, BlindStripInput

    _clear(conn)
    strips, _ = _seed_divergent(conn)
    conn.execute("INSERT INTO photometry_reference(sample_ref,paper_class,blue,green,red,minutes,measured_fog) "
                 "VALUES('LEAK','vc_rc',.1,.1,.1,4,.01)")
    baseline = model_versions.require_enabled(conn, "vc_rc")
    candidate = conn.execute("SELECT * FROM model_versions WHERE paper_class='vc_rc' AND method='direct_dose'").fetchone()
    leaky = [BlindStripInput(**strips[0]), BlindStripInput(**{**strips[1], "sample_ref": "LEAK"})]
    with pytest.raises(Exception):
        blind_tests.open_test(conn, BlindTestInput(code="BT-L", paper_class="vc_rc",
                                                   baseline_version=baseline["id"],
                                                   candidate_version=candidate["id"], strips=leaky), "admin")
    duplicate = [BlindStripInput(**strips[0]), BlindStripInput(**strips[1])]
    duplicate[1].sample_ref = duplicate[0].sample_ref
    with pytest.raises(Exception):
        blind_tests.open_test(conn, BlindTestInput(code="BT-D", paper_class="vc_rc",
                                                   baseline_version=baseline["id"],
                                                   candidate_version=candidate["id"], strips=duplicate), "admin")


def test_activation_rejected_when_baseline_moved(conn):
    from domain import blind_tests, model_versions
    from domain.contracts import BlindTestInput, BlindStripInput, RevealInput, BlindReading

    _clear(conn)
    strips, truth = _seed_divergent(conn)
    baseline = model_versions.require_enabled(conn, "vc_rc")
    candidate = conn.execute("SELECT * FROM model_versions WHERE paper_class='vc_rc' AND method='direct_dose'").fetchone()
    blind_tests.open_test(conn, BlindTestInput(code="BT-M", paper_class="vc_rc", baseline_version=baseline["id"],
                                               candidate_version=candidate["id"],
                                               strips=[BlindStripInput(**s) for s in strips]), "admin")
    blind_tests.submit_prediction(conn, "BT-M", baseline["id"], "operator")
    blind_tests.submit_prediction(conn, "BT-M", candidate["id"], "operator")
    blind_tests.reveal(conn, "BT-M", RevealInput(readings=[BlindReading(position=p, measured_fog=f)
                                                           for p, f in truth.items()]), "admin")
    # A different model is enabled for the paper class before activation is filed.
    other = conn.execute("SELECT * FROM model_versions WHERE paper_class='graded_fb' AND status='enabled'").fetchone()
    conn.execute("UPDATE model_versions SET status='draft' WHERE id=%s", (baseline["id"],))
    conn.execute("UPDATE model_versions SET status='enabled' WHERE id=%s", (other["id"],))
    with pytest.raises(Exception):
        blind_tests.activate(conn, "BT-M", "admin")


def test_queue_pins_version_and_survives_activation(conn):
    from domain import filter_calibration, model_versions
    from domain.contracts import TrialInput, PhotometerInput
    from domain import exposure_trials, photometric_evidence

    _clear(conn)
    _seed_divergent(conn)
    conn.execute("UPDATE installed_filters SET serial='R-OLD' WHERE room='RED-HALL'")
    conn.execute("DELETE FROM filter_trials")
    exposure_trials.create(conn, TrialInput(code="T-1", room="RED-HALL", current_serial="R-OLD",
                                            candidate_serial="R-NEW", paper_batch="RC-J08"), "operator")
    reading = photometric_evidence.append_meter(conn, "T-1", PhotometerInput(meter_ref="M-1", blue=.1, green=1.0,
                                                                             red=10.0, minutes=4))
    job = filter_calibration.queue(conn, "T-1")
    dispatch = conn.execute("SELECT model_version FROM prediction_dispatches WHERE job_id=%s", (job["id"],)).fetchone()
    pinned = model_versions.require_enabled(conn, "vc_rc")
    assert dispatch["model_version"] == pinned["id"]

    result = filter_calibration.model(conn, "T-1", reading["id"], dispatch["model_version"])
    assert result["model_version"] == pinned["id"]

    # Enabling a different version later must not change the queued job's pin.
    other = conn.execute("SELECT * FROM model_versions WHERE paper_class='vc_rc' AND method='direct_dose'").fetchone()
    conn.execute("UPDATE model_versions SET status='retired' WHERE id=%s", (pinned["id"],))
    conn.execute("UPDATE model_versions SET status='enabled' WHERE id=%s", (other["id"],))
    replay = filter_calibration.model(conn, "T-1", reading["id"], dispatch["model_version"])
    assert replay["model_version"] == pinned["id"]
    assert replay["model_label"] == pinned["label"]
