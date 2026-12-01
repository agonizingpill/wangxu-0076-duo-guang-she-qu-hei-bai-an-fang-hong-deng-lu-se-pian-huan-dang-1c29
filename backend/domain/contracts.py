"""Inputs for darkroom fit, measured channels and exposed paper pairs."""
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel,ConfigDict,Field

Code = Annotated[str, Field(min_length=2,max_length=45,pattern=r"^[A-Za-z0-9][A-Za-z0-9_.-]+$")]
Signal = Annotated[float,Field(ge=0,le=100,multiple_of=.0001)]


class PaperClass(StrEnum):
    GRADED = "graded_fb"
    VARIABLE = "vc_rc"


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid",allow_inf_nan=False)


class TrialInput(Input):
    code: Code
    room: Code
    current_serial: Code
    candidate_serial: Code
    paper_batch: Code


class Signals(Input):
    blue: Signal
    green: Signal
    red: Signal
    minutes: float = Field(gt=0,le=45,multiple_of=.01)


class CalibrateInput(Signals):
    sample_ref: Code
    paper_class: PaperClass
    measured_fog: float = Field(ge=0,le=1)


class PhotometerInput(Signals):
    meter_ref: Code


class CouponInput(Input):
    meter_run: int = Field(gt=0)
    paper_batch: Code
    control_ref: Code
    exposed_ref: Code
    control_density: float = Field(ge=0,le=3,multiple_of=.0001)
    exposed_density: float = Field(ge=0,le=3,multiple_of=.0001)


class ReleaseInput(Input):
    job_id: int = Field(gt=0)
    exposure: int = Field(gt=0)
    fitted_serial: Code
    seating_ref: Code


class ModelVersionInput(Input):
    paper_class: PaperClass
    label: Code
    method: Literal["principal_component","direct_dose"]


class BlindStripInput(Signals):
    sample_ref: Code


class BlindTestInput(Input):
    code: Code
    paper_class: PaperClass
    baseline_version: int = Field(gt=0)
    candidate_version: int = Field(gt=0)
    training_refs: list[Code] | None = Field(default=None,max_length=500)
    strips: list[BlindStripInput] = Field(min_length=2,max_length=200)


class BlindReading(Input):
    position: int = Field(gt=0)
    measured_fog: float = Field(ge=0,le=1,multiple_of=.00001)


class RevealInput(Input):
    readings: list[BlindReading] = Field(min_length=1,max_length=200)


class VoidInput(Input):
    reason: str = Field(min_length=3,max_length=200)
