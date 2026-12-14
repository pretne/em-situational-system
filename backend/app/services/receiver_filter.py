"""Peak-normalized power response and equivalent white noise bandwidth."""

import math
from dataclasses import dataclass
from typing import Literal

from app.models.multiband import ReceiverSpec, profile_parts, rectangle
from app.services.propagation import BOLTZMANN_NOISE_DBM_HZ


@dataclass(frozen=True)
class ResponseSegment:
    low_hz: float
    high_hz: float
    region: Literal["passband", "skirt"]
    response_power: float


@dataclass(frozen=True)
class ReceiverResponse:
    receiver_id: str
    segments: tuple[ResponseSegment, ...]
    equivalent_bandwidth_hz: float
    noise_dbm: float


def build_response(spec: ReceiverSpec) -> ReceiverResponse:
    profile = spec.response if spec.response is not None else (rectangle(spec.bandwidth_hz),)
    peak_db = min(s.attenuation_db for s in profile)
    segments = tuple(
        ResponseSegment(a, b, "passband" if inside else "skirt", 10 ** ((peak_db - db) / 10))
        for a, b, inside, db in profile_parts(spec, profile)
    )
    bandwidth = math.fsum((s.high_hz - s.low_hz) * s.response_power for s in segments)
    if not 0 < bandwidth < math.inf:
        raise ValueError("invalid equivalent noise bandwidth")
    noise = BOLTZMANN_NOISE_DBM_HZ + 10 * math.log10(bandwidth) + spec.noise_figure_db
    return ReceiverResponse(spec.receiver_id, segments, bandwidth, noise)
