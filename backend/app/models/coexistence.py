"""Typed inputs for the synthetic civil downlink study."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, field_validator, model_validator


BANDS_MHZ = {"lower": (11700, 12150), "upper": (12150, 12700)}
StudyCase = Literal["reference", "co_channel", "adjacent", "out_of_band"]


class StudyModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class Channel(StudyModel):
    band: Literal["lower", "upper"]
    center_mhz: float = Field(ge=11700, le=12700)
    bandwidth_mhz: float = Field(ge=1, le=250)

    @property
    def interval_mhz(self) -> tuple[float, float]:
        half = self.bandwidth_mhz / 2
        return self.center_mhz - half, self.center_mhz + half

    @model_validator(mode="after")
    def check_band_edges(self):
        low, high = self.interval_mhz
        band_low, band_high = BANDS_MHZ[self.band]
        if low < band_low or high > band_high:
            raise ValueError("channel passband must be inside its declared study band")
        return self


class CivilTransmitter(StudyModel):
    channel: Channel
    power_dbm: float = Field(ge=0, le=50)
    shoulder_width_mhz: float = Field(ge=0, le=250)
    shoulder_attenuation_db: float = Field(ge=10, le=100)


class CoexistenceScenario(StudyModel):
    desired: CivilTransmitter
    other: CivilTransmitter | None
    receiver_latitude_deg: float = Field(ge=-90, le=90)
    receiver_longitude_deg: float = Field(ge=-180, le=180)
    step_sec: int = Field(ge=1, le=120)
    steps: int = Field(ge=1, le=30)


StudyMethod = Literal["llm_direct", "llm_validated", "llm_feedback"]


def scenario_parameter(value: dict, path: str):
    """Retrieve an explicitly present parameter, including a null transmitter."""
    for key in path.split("."):
        if not isinstance(value, dict) or key not in value:
            raise KeyError(path)
        value = value[key]
    return value


def parameter_matches(expected, actual) -> bool:
    if type(expected) in {int, float}:
        return type(actual) in {int, float} and abs(expected - actual) <= 1e-6
    return expected == actual


_PARAMETER_TYPES = {
    **{name: info.rebuild_annotation() for name, info in CoexistenceScenario.model_fields.items()
       if name not in {"desired", "other"}},
    **{f"{system}.{name}": info.rebuild_annotation()
       for system in ("desired", "other") for name, info in CivilTransmitter.model_fields.items() if name != "channel"},
    **{f"{system}.channel.{name}": info.rebuild_annotation()
       for system in ("desired", "other") for name, info in Channel.model_fields.items()},
    "other": type(None),
}
_PARAMETER_VALIDATORS = {key: TypeAdapter(annotation) for key, annotation in _PARAMETER_TYPES.items()}


class CoexistenceDraftRequest(StudyModel):
    prompt: str = Field(min_length=1, max_length=1600)
    expected_case: StudyCase
    method: StudyMethod = "llm_feedback"
    fixed_parameters: dict[str, str | int | float | None] = Field(default_factory=dict, max_length=len(_PARAMETER_VALIDATORS))

    @field_validator("fixed_parameters")
    @classmethod
    def validate_fixed_parameters(cls, fixed: dict) -> dict:
        if "other" in fixed and any(path.startswith("other.") for path in fixed):
            raise ValueError("other=null cannot accompany fixed parameters for system B")
        for path, value in fixed.items():
            validator = _PARAMETER_VALIDATORS.get(path)
            if validator is None:
                raise ValueError(f"unknown scenario parameter {path}")
            try:
                validator.validate_python(value, strict=True)
            except ValidationError as exc:
                raise ValueError(f"invalid value for {path}") from exc
        return fixed
