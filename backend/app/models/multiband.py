"""Validated inputs for civil downlink spectra. All frequency intervals are half-open."""

import math
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class _Model(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, allow_inf_nan=False)


class FrequencyBand(_Model):
    band_id: str = Field(min_length=1)
    low_hz: float = Field(gt=0)
    high_hz: float

    @model_validator(mode="after")
    def check_edges(self):
        if self.high_hz <= self.low_hz:
            raise ValueError("band must have positive width")
        return self


class _Tuning(_Model):
    center_hz: float = Field(gt=0)
    bandwidth_hz: float = Field(gt=0)

    @property
    def edges(self) -> tuple[float, float]:
        half = self.bandwidth_hz / 2
        return self.center_hz - half, self.center_hz + half

    @model_validator(mode="after")
    def check_tuning(self):
        low, high = self.edges
        if not 0 < low < high < math.inf:
            raise ValueError("invalid absolute frequency interval")
        return self


class ChannelSpec(_Tuning):
    channel_id: str = Field(min_length=1)
    band: FrequencyBand

    @model_validator(mode="after")
    def check_channel(self):
        low, high = self.edges
        if low < self.band.low_hz or high > self.band.high_hz:
            raise ValueError("main channel outside its declared band")
        return self


class ProfileSegment(_Model):
    offset_low_hz: float
    offset_high_hz: float
    attenuation_db: float = Field(ge=0)

    @model_validator(mode="after")
    def check_segment(self):
        if self.offset_low_hz >= self.offset_high_hz:
            raise ValueError("profile segments must have positive width")
        if 10 ** (-self.attenuation_db / 10) == 0:
            raise ValueError("attenuation underflows; omit regions with zero response")
        return self


def _validate_profile(profile: tuple[ProfileSegment, ...], tuning: _Tuning):
    previous = 0.0
    low, high = tuning.edges
    intersects = False
    for segment in profile:
        left = tuning.center_hz + segment.offset_low_hz
        right = tuning.center_hz + segment.offset_high_hz
        if not (0 < left < right < math.inf and previous <= left):
            raise ValueError("profile requires positive, sorted, non-overlapping absolute intervals")
        intersects |= left < high and right > low
        previous = right
    if not intersects:
        raise ValueError("profile must cover at least part of the nominal channel")


class Provenance(_Model):
    kind: Literal["synthetic", "measured", "derived"] = "synthetic"
    source: str = Field(default="synthetic bench", min_length=1)
    version: str = Field(default="1", min_length=1)
    reference_bandwidth_hz: float = Field(default=1, gt=0)


class EmissionSpec(_Model):
    emission_id: str = Field(min_length=1)
    system_id: str = Field(min_length=1)
    satellite_id: str = Field(min_length=1)
    channel: ChannelSpec
    total_power_dbm: float
    shape: Literal["rectangle", "legacy_shoulders", "piecewise"] = "rectangle"
    segments: tuple[ProfileSegment, ...] = Field(default=(), strict=False)
    shoulder_width_hz: float | None = Field(default=None, ge=0)
    shoulder_attenuation_db: float | None = Field(default=None, ge=0)
    provenance: Provenance = Provenance()

    @model_validator(mode="after")
    def check_shape(self):
        if self.shape == "piecewise":
            _validate_profile(self.segments, self.channel)
        elif self.segments:
            raise ValueError("only piecewise spectra accept explicit segments")
        if self.shape == "legacy_shoulders":
            if self.shoulder_width_hz is None or self.shoulder_attenuation_db is None:
                raise ValueError("both legacy shoulder parameters are required")
            if self.channel.edges[0] <= self.shoulder_width_hz:
                raise ValueError("shoulder must stay above zero Hz")
        elif self.shoulder_width_hz is not None or self.shoulder_attenuation_db is not None:
            raise ValueError("shoulder parameters require legacy_shoulders")
        return self


class ReceiverSpec(_Tuning):
    receiver_id: str = Field(min_length=1)
    station_id: str = Field(min_length=1)
    noise_figure_db: float = Field(default=4.0, ge=0)
    # None selects the ideal rectangle. An explicitly empty response is invalid.
    response: tuple[ProfileSegment, ...] | None = Field(default=None, strict=False)
    provenance: Provenance = Provenance()

    @model_validator(mode="after")
    def check_response(self):
        if self.response is not None:
            _validate_profile(self.response, self)
        return self


def profile_parts(tuning: _Tuning, profile: tuple[ProfileSegment, ...]):
    """Split at nominal edges so component and region labels stay unambiguous."""
    low, high = tuning.edges
    for segment in profile:
        left = tuning.center_hz + segment.offset_low_hz
        right = tuning.center_hz + segment.offset_high_hz
        boundaries = [left, *(p for p in (low, high) if left < p < right), right]
        for a, b in zip(boundaries, boundaries[1:]):
            yield a, b, low <= a < high, segment.attenuation_db


def rectangle(width_hz: float) -> ProfileSegment:
    return ProfileSegment(offset_low_hz=-width_hz / 2, offset_high_hz=width_hz / 2, attenuation_db=0)


class SpectrumSegment(_Model):
    emission_id: str = Field(min_length=1)
    segment_id: int = Field(ge=0)
    component: Literal["main", "shoulder"]
    low_hz: float = Field(gt=0)
    high_hz: float
    psd_mw_hz: float = Field(gt=0)

    @model_validator(mode="after")
    def check_edges(self):
        if self.high_hz <= self.low_hz:
            raise ValueError("spectrum segment must have positive width")
        return self

    @classmethod
    def from_dbm_per_mhz(cls, emission_id, segment_id, component, low_hz, high_hz, density_dbm_mhz):
        """Convert a legacy density to mW/Hz, with input edges already in Hz."""
        return cls(emission_id=emission_id, segment_id=segment_id, component=component,
                   low_hz=low_hz, high_hz=high_hz, psd_mw_hz=10 ** ((density_dbm_mhz - 60) / 10))


class ReceptionTask(_Model):
    link_id: str = Field(min_length=1)
    receiver_id: str = Field(min_length=1)
    desired_emission_id: str = Field(min_length=1)


class MultiBandScenario(_Model):
    """Register each active carrier once, independently of its reception tasks."""
    # FastAPI and EM both decode JSON arrays to lists before model validation.
    emissions: tuple[EmissionSpec, ...] = Field(min_length=1, strict=False)
    receivers: tuple[ReceiverSpec, ...] = Field(min_length=1, strict=False)
    tasks: tuple[ReceptionTask, ...] = Field(min_length=1, strict=False)

    def validate_entities(self, satellites: list[str], stations: list[str]) -> None:
        known_sats, known_sites = set(satellites), set(stations)
        if len(known_sats) != len(satellites) or len(known_sites) != len(stations):
            raise ValueError("duplicate satellite or station ID")
        if any(e.satellite_id not in known_sats for e in self.emissions):
            raise ValueError("unknown satellite")
        if any(r.station_id not in known_sites for r in self.receivers):
            raise ValueError("unknown ground station")

    @model_validator(mode="after")
    def check_registry(self):
        sources = {e.emission_id for e in self.emissions}
        receivers = {r.receiver_id for r in self.receivers}
        if len(sources) != len(self.emissions):
            raise ValueError("duplicate emission_id")
        if len(receivers) != len(self.receivers):
            raise ValueError("duplicate receiver_id")
        if len({t.link_id for t in self.tasks}) != len(self.tasks):
            raise ValueError("duplicate link_id")
        for task in self.tasks:
            if task.receiver_id not in receivers or task.desired_emission_id not in sources:
                raise ValueError(f"unknown receiver or emission for {task.link_id}")
        bands, channels = {}, {}
        for source in self.emissions:
            channel = source.channel
            band = channel.band
            if bands.setdefault(band.band_id, band) != band:
                raise ValueError(f"inconsistent band {band.band_id}")
            if channels.setdefault(channel.channel_id, channel) != channel:
                raise ValueError(f"inconsistent channel {channel.channel_id}")
        return self


class InterferenceContribution(_Model):
    emission_id: str
    system_id: str
    satellite_id: str
    receiver_id: str
    source_band: str
    receiver_band: str
    channel_relation: Literal["co_center", "partial_overlap", "touching", "separated"]
    main_overlap_hz: float = Field(ge=0)
    guard_hz: float = Field(ge=0)
    tx_segment_id: int
    rx_segment_id: int
    component: Literal["main", "shoulder"]
    region: Literal["passband", "skirt"]
    low_hz: float
    high_hz: float
    psd_mw_hz: float
    response_power: float
    power_mw: float = Field(gt=0)


class PathGeometry(_Model):
    range_km: float = Field(gt=0)
    elevation_deg: float
    visible: bool


class MultiBandSnapshot(_Model):
    """One receiver and one desired carrier at one instant; null means unavailable."""
    timestamp: datetime
    link_id: str
    receiver_id: str
    station_id: str
    desired_emission_id: str
    receiver_band: str
    status: Literal["valid", "target_not_visible", "no_desired_power", "missing_data"]
    visible_emission_ids: tuple[str, ...]
    missing_emission_ids: tuple[str, ...]
    geometry_by_satellite: dict[str, PathGeometry]
    # Visible spectra at this station, before applying the receiving filter.
    received_spectrum: tuple[SpectrumSegment, ...] = ()
    equivalent_bandwidth_hz: float = Field(gt=0)
    noise_mw: float = Field(gt=0)
    signal_mw: float | None = Field(default=None, ge=0)
    desired_shoulder_mw: float | None = Field(default=None, ge=0)
    interference_mw: float | None = Field(default=None, ge=0)
    interference_dbm: float | None = None
    sinr_db: float | None = None
    contributions: tuple[InterferenceContribution, ...] = ()
    by_emission_mw: dict[str, float] | None = None
    band_matrix_mw: dict[str, dict[str, float]] | None = None
