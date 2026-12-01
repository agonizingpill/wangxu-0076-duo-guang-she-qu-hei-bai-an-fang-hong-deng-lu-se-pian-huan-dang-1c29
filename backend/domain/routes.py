"""Expose simulated darkroom setup, paper evidence and replacement APIs."""
from fastapi import APIRouter,Depends,Query

from core.access import allow
from core.db import transaction
from domain import blind_tests,exposure_trials,filter_calibration,installation,model_versions,photometric_evidence
from domain.contracts import (BlindTestInput,CalibrateInput,CouponInput,ModelVersionInput,PhotometerInput,
                              ReleaseInput,RevealInput,TrialInput,VoidInput)

router=APIRouter(tags=["暗房滤片与复照"])


@router.get("/darkrooms/{code}")
def room(code: str,_actor=Depends(allow())):
    with transaction() as c:
        room=installation.room(c,code)
        return {"room":room,"paper":c.execute("SELECT * FROM paper_batches ORDER BY batch").fetchall(),
                "filters":c.execute("SELECT * FROM red_filters WHERE frame_family=%s ORDER BY serial",
                                    (room["frame_family"],)).fetchall()}


@router.post("/photometric-reference",status_code=201)
def reference(body: CalibrateInput,_actor=Depends(allow("admin"))):
    with transaction() as c:
        return photometric_evidence.add_reference(c,body)


@router.post("/filter-trials",status_code=201)
def trial(body: TrialInput,actor=Depends(allow("operator","admin"))):
    with transaction() as c:
        return exposure_trials.create(c,body,actor["username"])


@router.get("/filter-trials/{code}")
def record(code: str,_actor=Depends(allow())):
    with transaction() as c:
        c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        trial=exposure_trials.read(c,code)
        dispatches=c.execute(
            """
            SELECT d.job_id,d.model_version,d.dispatched_at,m.label,m.method
            FROM prediction_dispatches d JOIN model_versions m ON m.id=d.model_version
            WHERE d.job_id IN (SELECT id FROM jobs WHERE payload->>'trial'=%s) ORDER BY d.job_id
            """,(code,),
        ).fetchall()
        return {"trial":trial,"photometer":photometric_evidence.latest_meter(c,code),
                "paper_exposure":photometric_evidence.latest_exposure(c,code),
                "release":filter_calibration.release(c,code),"predictions":dispatches}


@router.post("/filter-trials/{code}/photometer",status_code=201)
def measure(code: str,body: PhotometerInput,_actor=Depends(allow("operator","admin"))):
    with transaction() as c:
        return photometric_evidence.append_meter(c,code,body)


@router.post("/filter-trials/{code}/fog-model",status_code=202)
def model(code: str,_actor=Depends(allow("operator","admin"))):
    with transaction() as c:
        return filter_calibration.queue(c,code)


@router.post("/filter-trials/{code}/paper-exposure",status_code=201)
def paper(code: str,body: CouponInput,actor=Depends(allow("operator","admin"))):
    with transaction() as c:
        return photometric_evidence.witness(c,code,body,actor["username"])


@router.post("/filter-trials/{code}/replacement",status_code=201)
def swap(code: str,body: ReleaseInput,actor=Depends(allow("admin"))):
    with transaction() as c:
        return filter_calibration.sign(c,code,body,actor["username"])


@router.get("/model-versions")
def versions(paper_class: str|None=Query(None,pattern=r"^(graded_fb|vc_rc)$"),_actor=Depends(allow())):
    with transaction() as c:
        return model_versions.listing(c,paper_class)


@router.post("/model-versions",status_code=201)
def register_version(body: ModelVersionInput,actor=Depends(allow("admin"))):
    with transaction() as c:
        return model_versions.create(c,body,actor["username"])


@router.get("/blind-tests")
def blind_list(paper_class: str|None=Query(None,pattern=r"^(graded_fb|vc_rc)$"),_actor=Depends(allow())):
    with transaction() as c:
        return blind_tests.listing(c,paper_class)


@router.post("/blind-tests",status_code=201)
def blind_open(body: BlindTestInput,actor=Depends(allow("admin"))):
    with transaction() as c:
        return blind_tests.open_test(c,body,actor["username"])


@router.get("/blind-tests/{code}")
def blind_record(code: str,_actor=Depends(allow())):
    with transaction() as c:
        return blind_tests.stored_result(c,code)


@router.post("/blind-tests/{code}/predictions/{version_id}",status_code=201)
def blind_predict(code: str,version_id: int,actor=Depends(allow("admin","operator"))):
    with transaction() as c:
        return blind_tests.submit_prediction(c,code,version_id,actor["username"])


@router.post("/blind-tests/{code}/reveal",status_code=201)
def blind_reveal(code: str,body: RevealInput,actor=Depends(allow("admin"))):
    with transaction() as c:
        return blind_tests.reveal(c,code,body,actor["username"])


@router.post("/blind-tests/{code}/activate",status_code=201)
def blind_activate(code: str,actor=Depends(allow("admin"))):
    with transaction() as c:
        return blind_tests.activate(c,code,actor["username"])


@router.post("/blind-tests/{code}/void",status_code=201)
def blind_void(code: str,body: VoidInput,actor=Depends(allow("admin"))):
    with transaction() as c:
        return blind_tests.void(c,code,body.reason,actor["username"])
