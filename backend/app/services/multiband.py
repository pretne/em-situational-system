"""Civil multi-carrier reception using EM orbital geometry and propagation."""

import math
from collections import defaultdict
from collections.abc import Mapping
from dataclasses import asdict
from datetime import datetime

from app.models.multiband import (
    ChannelSpec, InterferenceContribution, MultiBandScenario, MultiBandSnapshot,
    PathGeometry, SpectrumSegment,
)
from app.models.schemas import GroundStationModel, LinkType
from app.services.emission_spectrum import build_emission
from app.services.orbit import OrbitEngine, _ecef_from_latlon
from app.services.propagation import total_propagation_loss
from app.services.receiver_filter import build_response
from app.services.spectral_coupling import integrate_segments, sinr_db

# Same fixed effective gains and no frequency shift as the original civil benchmark.
TX_GAIN_DBI = 36.0
RX_GAIN_DBI = 24.0
Spectrum = tuple[SpectrumSegment, ...]


def _relation(source: ChannelSpec, target: ChannelSpec):
    """Compare nominal channels, independently of any filter or emission shoulder."""
    a, b = source.edges
    c, d = target.edges
    width = min(b, d) - max(a, c)
    if source.center_hz == target.center_hz:
        relation = "co_center"
    elif width > 0:
        relation = "partial_overlap"
    elif width == 0:
        relation = "touching"
    else:
        relation = "separated"
    return relation, max(width, 0.0), max(-width, 0.0)


def _path(orbit: OrbitEngine, station: GroundStationModel, position: dict) -> PathGeometry | None:
    required = ("latitude", "longitude", "altitude_m", "ecef_m")
    if any(position.get(k) is None for k in required):
        return None
    coords = position["ecef_m"]
    if len(coords) != 3 or not all(math.isfinite(v) for v in (
        *coords, position["latitude"], position["longitude"], position["altitude_m"],
        station.latitude, station.longitude, station.altitude_m, station.visible_elevation_deg,
    )):
        return None
    target = _ecef_from_latlon(station.latitude, station.longitude, station.altitude_m)
    distance = math.dist(coords, target) / 1000
    if distance <= 0 or not math.isfinite(distance):
        return None
    elevation = orbit._elevation_deg(
        position["latitude"], position["longitude"], position["altitude_m"],
        station.latitude, station.longitude, station.altitude_m,
    )
    return PathGeometry(range_km=distance, elevation_deg=elevation,
                        visible=elevation >= station.visible_elevation_deg)


def _propagate(spectrum: Spectrum, path: PathGeometry) -> Spectrum:
    if not path.visible:
        return ()
    received = []
    for s in spectrum:
        frequency = (s.low_hz + s.high_hz) / 2
        losses = total_propagation_loss(path.range_km * 1000, frequency, path.elevation_deg, LinkType.SGL)
        gain = 10 ** ((TX_GAIN_DBI + RX_GAIN_DBI - losses["total_loss_db"]) / 10)
        received.append(SpectrumSegment(
            emission_id=s.emission_id, segment_id=s.segment_id, component=s.component,
            low_hz=s.low_hz, high_hz=s.high_hz, psd_mw_hz=s.psd_mw_hz * gain,
        ))
    return tuple(received)


class MultiBandEngine:
    """Reuse static spectra across time steps. All geometry caches are local to a time step."""

    def __init__(self, scenario: MultiBandScenario):
        self.sources = {s.emission_id: s for s in scenario.emissions}
        self.receivers = {r.receiver_id: r for r in scenario.receivers}
        self.tasks = {t.link_id: t for t in scenario.tasks}
        self.emitted = {key: build_emission(s) for key, s in self.sources.items()}
        self.responses = {key: build_response(r) for key, r in self.receivers.items()}

    def evaluate_link(
        self, link_id: str, when: datetime, received: Mapping[str, Spectrum],
        geometry: Mapping[str, PathGeometry] | None = None,
    ) -> MultiBandSnapshot:
        """A missing key indicates unknown geometry. An empty spectrum means below the horizon."""
        task = self.tasks[link_id]
        receiver = self.receivers[task.receiver_id]
        response = self.responses[task.receiver_id]
        wanted = task.desired_emission_id
        target = self.sources[wanted].channel
        target_band = target.band.band_id
        for key, spectrum in received.items():
            if key not in self.sources or any(s.emission_id != key for s in spectrum):
                raise ValueError(f"received spectrum does not match registry: {key}")
        missing = tuple(k for k in self.sources if k not in received)
        visible = tuple(k for k in self.sources if received.get(k))
        noise = 10 ** (response.noise_dbm / 10)
        common = dict(
            timestamp=when, link_id=link_id, receiver_id=task.receiver_id, station_id=receiver.station_id,
            desired_emission_id=wanted, receiver_band=target_band,
            visible_emission_ids=visible, missing_emission_ids=missing,
            geometry_by_satellite=dict(geometry or {}),
            received_spectrum=tuple(segment for key in visible for segment in received[key]),
            equivalent_bandwidth_hz=response.equivalent_bandwidth_hz, noise_mw=noise,
        )
        if missing:
            return MultiBandSnapshot(**common, status="missing_data")
        if not received[wanted]:
            return MultiBandSnapshot(**common, status="target_not_visible")

        desired = integrate_segments(received[wanted], response)
        signal = math.fsum(s.power_mw for s in desired if s.component == "main")
        shoulders = math.fsum(s.power_mw for s in desired if s.component == "shoulder")
        rows = []
        by_emission = {}
        bands = defaultdict(list)
        for key, source in self.sources.items():
            if key == wanted:
                continue
            parts = integrate_segments(received[key], response)
            by_emission[key] = math.fsum(p.power_mw for p in parts)
            band = source.channel.band.band_id
            bands[band].append(by_emission[key])
            relation, overlap, guard = _relation(source.channel, target)
            for p in parts:
                rows.append(InterferenceContribution(
                    **asdict(p), power_mw=p.power_mw, system_id=source.system_id,
                    satellite_id=source.satellite_id, source_band=band, receiver_band=target_band,
                    channel_relation=relation, main_overlap_hz=overlap, guard_hz=guard,
                ))
        total = math.fsum(by_emission.values())
        return MultiBandSnapshot(
            **common, status="valid" if signal else "no_desired_power",
            signal_mw=signal, desired_shoulder_mw=shoulders, interference_mw=total,
            interference_dbm=10 * math.log10(total) if total else None,
            sinr_db=sinr_db(signal, total, noise), contributions=tuple(rows),
            by_emission_mw=by_emission,
            band_matrix_mw={band: {target_band: math.fsum(values)} for band, values in bands.items()},
        )

    def at(self, orbit: OrbitEngine, when: datetime) -> dict[str, MultiBandSnapshot]:
        """Propagate a satellite once, then evaluate its path independently for every site."""
        available = {sat.id for sat in orbit.satellites}
        sat_ids = {source.satellite_id for source in self.sources.values()}
        positions = {key: orbit.propagate(key, when) for key in sorted(sat_ids & available)}
        stations = {self.receivers[t.receiver_id].station_id for t in self.tasks.values()}
        result = {}
        for station_id in sorted(stations):
            station = orbit.ground_stations.get(station_id)
            geometry = {}
            if station is not None:
                for sat_id, position in positions.items():
                    path = _path(orbit, station, position)
                    if path is not None:
                        geometry[sat_id] = path
            received = {
                key: _propagate(self.emitted[key], geometry[source.satellite_id])
                for key, source in self.sources.items() if source.satellite_id in geometry
            }
            for link_id, task in self.tasks.items():
                if self.receivers[task.receiver_id].station_id == station_id:
                    result[link_id] = self.evaluate_link(link_id, when, received, geometry)
        return result
