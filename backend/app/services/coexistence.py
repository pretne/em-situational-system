"""Reproducible civil coexistence study using EM geometry and link-budget functions."""

import math
from datetime import datetime, timedelta, timezone
from typing import NamedTuple

from app.models.coexistence import CivilTransmitter, CoexistenceScenario, StudyCase
from app.models.schemas import GroundStationModel, LinkType
from app.services.orbit import OrbitEngine, _ecef_from_latlon, generate_orbital_elements_constellation
from app.services.propagation import (
    BOLTZMANN_NOISE_DBM_HZ,
    DEFAULT_NOISE_FIGURE_DB,
    dbm_to_mw,
    mw_to_dbm,
    total_propagation_loss,
)


EPOCH = datetime(2026, 6, 15, 12, tzinfo=timezone.utc)


class EmissionSegment(NamedTuple):
    low_mhz: float
    high_mhz: float
    power_mw: float
    component: str


def emission_segments(tx: CivilTransmitter) -> list[EmissionSegment]:
    low, high = tx.channel.interval_mhz
    width = tx.shoulder_width_mhz
    relative_density = 10 ** (-tx.shoulder_attenuation_db / 10)
    density = dbm_to_mw(tx.power_dbm) / (high - low + 2 * width * relative_density)
    main = EmissionSegment(low, high, density * (high - low), "in_band")
    if width == 0:
        return [main]
    wing_power = density * relative_density * width
    return [
        EmissionSegment(low - width, low, wing_power, "out_of_band"),
        main,
        EmissionSegment(high, high + width, wing_power, "out_of_band"),
    ]


def overlap_mhz(left: tuple[float, float], right: tuple[float, float]) -> float:
    return max(0.0, min(left[1], right[1]) - max(left[0], right[0]))


def _received_spectrum(tx: CivilTransmitter, orbit: OrbitEngine, station: GroundStationModel, source: str, when: datetime) -> list[EmissionSegment]:
    position = orbit.propagate(source, when)
    elevation = orbit._elevation_deg(
        position["latitude"], position["longitude"], position["altitude_m"],
        station.latitude, station.longitude, station.altitude_m,
    )
    if elevation < station.visible_elevation_deg:
        return []
    receiver = {"ecef_m": _ecef_from_latlon(station.latitude, station.longitude, station.altitude_m)}
    spectrum = []
    for segment in emission_segments(tx):
        freq_hz = (segment.low_mhz + segment.high_mhz) * 0.5e6
        geometry = orbit.link_geometry(position, receiver, freq_hz)
        loss = total_propagation_loss(1000 * geometry["range_km"], freq_hz, elevation, LinkType.SGL)
        # Fixed effective gains match the EM SGL baseline. No pointing model is implied.
        power_mw = segment.power_mw * 10 ** ((36 + 24 - loss["total_loss_db"]) / 10)
        spectrum.append(segment._replace(power_mw=power_mw))
    return spectrum


def _in_passband(segment: EmissionSegment, passband: tuple[float, float]) -> float:
    width = overlap_mhz((segment.low_mhz, segment.high_mhz), passband)
    return segment.power_mw * width / (segment.high_mhz - segment.low_mhz)


def reference_scenario(case: StudyCase) -> CoexistenceScenario:
    """Reviewed synthetic control configurations shared by the CLI and API."""
    settings = {
        "reference": None,
        "co_channel": ("lower", 12000, 0),
        "adjacent": ("lower", 12120, 75),
        "out_of_band": ("upper", 12220, 200),
    }
    other = None
    if settings[case] is not None:
        band, center, shoulder = settings[case]
        other = CivilTransmitter(
            channel={"band": band, "center_mhz": center, "bandwidth_mhz": 50},
            power_dbm=30, shoulder_width_mhz=shoulder, shoulder_attenuation_db=30,
        )
    return CoexistenceScenario(
        desired={"channel": {"band": "lower", "center_mhz": 12000, "bandwidth_mhz": 50},
                 "power_dbm": 30, "shoulder_width_mhz": 0, "shoulder_attenuation_db": 30},
        other=other, receiver_latitude_deg=0, receiver_longitude_deg=0, step_sec=20, steps=15,
    )


def run_study(scenario: CoexistenceScenario) -> dict:
    station = GroundStationModel(id="rx_a", name="合成接收站 A", latitude=scenario.receiver_latitude_deg,
                                 longitude=scenario.receiver_longitude_deg, visible_elevation_deg=10)
    satellites = generate_orbital_elements_constellation([
        {"id": "system_a", "altitude_km": 550, "inclination_deg": 53},
        {"id": "system_b", "altitude_km": 600, "inclination_deg": 55, "raan_deg": 3},
    ], EPOCH)
    orbit = OrbitEngine(satellites, [station], epoch=EPOCH)
    desired, other = scenario.desired, scenario.other
    passband = desired.channel.interval_mhz
    main_overlap = overlap_mhz(passband, other.channel.interval_mhz) if other else 0.0
    noise_dbm = BOLTZMANN_NOISE_DBM_HZ + 10 * math.log10(desired.channel.bandwidth_mhz * 1e6) + DEFAULT_NOISE_FIGURE_DB
    noise_mw = dbm_to_mw(noise_dbm)
    samples = []
    for index in range(scenario.steps):
        seconds = index * scenario.step_sec
        when = EPOCH + timedelta(seconds=seconds)
        wanted_spectrum = _received_spectrum(desired, orbit, station, "system_a", when)
        other_spectrum = _received_spectrum(other, orbit, station, "system_b", when) if other else []
        signal_mw = sum(_in_passband(segment, passband) for segment in wanted_spectrum)
        contributions = []
        for segment in other_spectrum:
            power_mw = _in_passband(segment, passband)
            if signal_mw > 0 and power_mw > 0:
                contributions.append({
                    "source": "system_b", "receiver": "rx_a", "source_band": other.channel.band,
                    "receiver_band": desired.channel.band, "component": segment.component,
                    "low_mhz": max(segment.low_mhz, passband[0]),
                    "high_mhz": min(segment.high_mhz, passband[1]), "power_mw": power_mw,
                })
        interference_mw = sum(row["power_mw"] for row in contributions)
        samples.append({
            "timestamp": when.isoformat(), "elapsed_sec": seconds, "link_id": "system_a_rx_a",
            "signal_visible": bool(wanted_spectrum), "other_visible": bool(other_spectrum),
            "interference_dbm": mw_to_dbm(interference_mw) if interference_mw else None,
            "noise_dbm": noise_dbm,
            "sinr_db": mw_to_dbm(signal_mw) - mw_to_dbm(noise_mw + interference_mw) if signal_mw else None,
            "contributions": contributions,
            "spectrum": [
                {"source": source, "low_mhz": segment.low_mhz, "high_mhz": segment.high_mhz,
                 "component": segment.component,
                 "psd_dbm_per_mhz": mw_to_dbm(segment.power_mw / (segment.high_mhz - segment.low_mhz))}
                for source, spectrum in (("system_a", wanted_spectrum), ("system_b", other_spectrum))
                for segment in spectrum
            ],
        })
    return {"scenario": scenario.model_dump(), "main_overlap_mhz": main_overlap,
            "receive_passband_mhz": list(passband), "samples": samples}
