"""Single-emission spectral integration at the receiver input (Hz, mW)."""

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from app.models.multiband import SpectrumSegment
from app.services.receiver_filter import ReceiverResponse


@dataclass(frozen=True)
class Contribution:
    emission_id: str
    receiver_id: str
    tx_segment_id: int
    rx_segment_id: int
    component: Literal["main", "shoulder"]
    region: Literal["passband", "skirt"]
    low_hz: float
    high_hz: float
    psd_mw_hz: float
    response_power: float

    @property
    def power_mw(self) -> float:
        return self.psd_mw_hz * (self.high_hz - self.low_hz) * self.response_power


def integrate_segments(spectrum: Sequence[SpectrumSegment], receiver: ReceiverResponse) -> tuple[Contribution, ...]:
    """Intersect two sorted piecewise spectra in O(K + U). No frequency grid is involved."""
    if not spectrum:
        return ()
    seen = set()
    previous = 0.0
    for s in spectrum:
        if s.emission_id != spectrum[0].emission_id or s.segment_id in seen:
            raise ValueError("expected unique segment IDs for a single emission")
        if s.low_hz < previous:
            raise ValueError("spectrum must be sorted and disjoint")
        previous = s.high_hz
        seen.add(s.segment_id)

    contributions = []
    i = j = 0
    while i < len(spectrum) and j < len(receiver.segments):
        tx = spectrum[i]
        rx = receiver.segments[j]
        low = max(tx.low_hz, rx.low_hz)
        high = min(tx.high_hz, rx.high_hz)
        if high > low:
            contributions.append(Contribution(
                emission_id=tx.emission_id, receiver_id=receiver.receiver_id,
                tx_segment_id=tx.segment_id, rx_segment_id=j, component=tx.component,
                region=rx.region, low_hz=low, high_hz=high,
                psd_mw_hz=tx.psd_mw_hz, response_power=rx.response_power,
            ))
        # Both indices advance at shared endpoints.
        if tx.high_hz <= rx.high_hz:
            i += 1
        if rx.high_hz <= tx.high_hz:
            j += 1
    return tuple(contributions)


def sinr_db(signal_mw: float, interference_mw: float, noise_mw: float) -> float | None:
    if not all(math.isfinite(p) for p in (signal_mw, interference_mw, noise_mw)):
        raise ValueError("link powers must be finite")
    if signal_mw < 0 or interference_mw < 0 or noise_mw <= 0:
        raise ValueError("negative link power or missing noise")
    if signal_mw == 0:
        return None
    return 10 * (math.log10(signal_mw) - math.log10(interference_mw + noise_mw))
