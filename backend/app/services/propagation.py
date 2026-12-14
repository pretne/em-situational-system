"""Electromagnetic propagation, link budget, and SINR calculation."""

from __future__ import annotations

import math
from typing import Any

from app.models.multiband import MultiBandSnapshot
from app.models.schemas import LinkConfigModel, LinkState, LinkType, RiskLevel
from app.services.jammer import JammerEngine
from app.services.orbit import OrbitEngine, _ecef_from_latlon

LIGHT_SPEED_M_S = 299_792_458.0
BOLTZMANN_NOISE_DBM_HZ = -174.0
DEFAULT_NOISE_FIGURE_DB = 4.0

ITU_REFERENCES = {
    "P.525": "Free-space attenuation",
    "P.676": "Atmospheric gaseous attenuation",
    "P.618": "Earth-space propagation and scintillation",
    "P.838": "Rain specific attenuation",
}


def free_space_path_loss_db(dist_m: float, freq_hz: float) -> float:
    """ITU-R P.525 free-space path loss."""
    return 20 * math.log10(max(dist_m, 1.0)) + 20 * math.log10(max(freq_hz, 1.0)) - 147.55


def sinr_to_risk(sinr_db: float) -> RiskLevel:
    if sinr_db < 0:
        return RiskLevel.UNAVAILABLE
    if sinr_db < 5:
        return RiskLevel.SEVERE
    if sinr_db < 10:
        return RiskLevel.MODERATE
    if sinr_db < 15:
        return RiskLevel.MILD
    return RiskLevel.NORMAL


def dbm_to_mw(dbm: float) -> float:
    if dbm <= -250:
        return 0.0
    return 10 ** (dbm / 10.0)


def mw_to_dbm(mw: float) -> float:
    return 10.0 * math.log10(max(mw, 1e-18))


def _slant_factor(elevation_deg: float) -> float:
    elevation = max(5.0, min(90.0, elevation_deg))
    return 1.0 / max(math.sin(math.radians(elevation)), 0.0872)


def gaseous_attenuation_db(freq_hz: float, elevation_deg: float, link_type: LinkType) -> float:
    if link_type == LinkType.ISL:
        return 0.0
    freq_ghz = freq_hz / 1e9
    slant = min(_slant_factor(elevation_deg), 6.0)
    oxygen = 0.006 + 0.00055 * max(freq_ghz - 10.0, 0.0)
    water_vapour = 0.0025 * (freq_ghz / 10.0) ** 1.35
    return round((oxygen + water_vapour) * slant * 2.2, 3)


def _rain_coefficients(freq_ghz: float) -> tuple[float, float]:
    points = [(10.0, 0.0101, 1.276), (12.0, 0.0188, 1.217), (15.0, 0.0367, 1.154), (20.0, 0.0751, 1.099), (25.0, 0.124, 1.061), (30.0, 0.187, 1.021)]
    if freq_ghz <= points[0][0]:
        return points[0][1], points[0][2]
    if freq_ghz >= points[-1][0]:
        return points[-1][1], points[-1][2]
    for left, right in zip(points, points[1:]):
        if left[0] <= freq_ghz <= right[0]:
            ratio = (freq_ghz - left[0]) / (right[0] - left[0])
            log_k = math.log10(left[1]) + ratio * (math.log10(right[1]) - math.log10(left[1]))
            alpha = left[2] + ratio * (right[2] - left[2])
            return 10 ** log_k, alpha
    return points[-1][1], points[-1][2]


def rain_attenuation_db(freq_hz: float, elevation_deg: float, link_type: LinkType, rain_rate_mm_h: float = 12.0) -> float:
    if link_type == LinkType.ISL:
        return 0.0
    freq_ghz = freq_hz / 1e9
    k, alpha = _rain_coefficients(freq_ghz)
    gamma_r = k * (max(rain_rate_mm_h, 0.0) ** alpha)
    effective_path_km = min(5.0 * _slant_factor(elevation_deg), 28.0)
    reduction_factor = 1.0 / (1.0 + effective_path_km / 35.0)
    return round(gamma_r * effective_path_km * reduction_factor, 3)


def scintillation_margin_db(freq_hz: float, elevation_deg: float, link_type: LinkType) -> float:
    if link_type == LinkType.ISL:
        return 0.0
    freq_ghz = freq_hz / 1e9
    elevation_penalty = max(0.0, (20.0 - elevation_deg) / 20.0)
    return round(0.18 + elevation_penalty * 0.7 + 0.012 * max(freq_ghz - 10.0, 0.0), 3)


def ionospheric_loss_db(freq_hz: float, link_type: LinkType, space_weather_index: float = 0.35) -> float:
    if link_type == LinkType.ISL:
        return 0.0
    freq_ghz = max(freq_hz / 1e9, 1.0)
    return round(max(0.0, min(1.8, 0.08 * space_weather_index * (14.0 / freq_ghz) ** 1.7)), 3)


def terrain_obstruction_loss_db(elevation_deg: float, link_type: LinkType, terrain_mask_deg: float = 3.0) -> float:
    if link_type == LinkType.ISL:
        return 0.0
    clearance = elevation_deg - terrain_mask_deg
    if clearance >= 5.0:
        return 0.0
    return round(max(0.0, min(18.0, (5.0 - clearance) * 2.4)), 3)


def space_weather_margin_db(freq_hz: float, link_type: LinkType, kp_index: float = 2.0) -> float:
    freq_ghz = freq_hz / 1e9
    if link_type == LinkType.SGL:
        return round(max(0.0, min(1.2, 0.025 * kp_index * (freq_ghz / 14.0))), 3)
    return round(max(0.0, min(0.8, 0.018 * kp_index * (freq_ghz / 22.0))), 3)


def total_propagation_loss(dist_m: float, freq_hz: float, elevation_deg: float, link_type: LinkType) -> dict[str, Any]:
    fspl = free_space_path_loss_db(dist_m, freq_hz)
    gas = gaseous_attenuation_db(freq_hz, elevation_deg, link_type)
    rain = rain_attenuation_db(freq_hz, elevation_deg, link_type)
    scint = scintillation_margin_db(freq_hz, elevation_deg, link_type)
    iono = ionospheric_loss_db(freq_hz, link_type)
    terrain = terrain_obstruction_loss_db(elevation_deg, link_type)
    weather = space_weather_margin_db(freq_hz, link_type)
    total = fspl + gas + rain + scint + iono + terrain + weather
    return {
        "total_loss_db": round(total, 3),
        "free_space_loss_db": round(fspl, 3),
        "gaseous_loss_db": gas,
        "rain_loss_db": rain,
        "scintillation_margin_db": scint,
        "ionospheric_loss_db": iono,
        "terrain_obstruction_loss_db": terrain,
        "space_weather_margin_db": weather,
        "elevation_deg": round(elevation_deg, 3),
        "references": ITU_REFERENCES,
    }


def required_sinr_db(modulation: str | None) -> float:
    key = (modulation or "").upper()
    if "16QAM" in key:
        return 12.0
    if "8PSK" in key:
        return 9.0
    if "QPSK" in key:
        return 6.0
    if "BPSK" in key:
        return 3.0
    return 6.0


def ber_from_sinr(sinr_db: float, modulation: str | None) -> float:
    linear = 10 ** (sinr_db / 10.0)
    key = (modulation or "").upper()
    if "8PSK" in key:
        value = math.erfc(math.sqrt(max(linear, 0.0)) * math.sin(math.pi / 8.0))
    elif "16QAM" in key:
        value = 0.75 * math.erfc(math.sqrt(max(linear, 0.0) / 10.0))
    else:
        value = 0.5 * math.erfc(math.sqrt(max(linear, 0.0)))
    return round(max(1e-9, min(0.5, value)), 9)


def capacity_mbps(bandwidth_hz: float, sinr_db: float) -> float:
    linear = 10 ** (sinr_db / 10.0)
    capacity_bps = bandwidth_hz * math.log2(1.0 + max(linear, 0.0))
    return round(capacity_bps / 1_000_000.0, 3)


def link_availability(sinr_db: float, modulation: str | None, active_jammers: list[dict[str, Any]]) -> dict[str, Any]:
    required = required_sinr_db(modulation)
    margin = sinr_db - required
    probability = max(0.0, min(1.0, (margin + 8.0) / 18.0))
    if len(active_jammers) >= 3:
        probability *= 0.94
    state = "available"
    if probability < 0.2:
        state = "outage"
    elif probability < 0.55:
        state = "degraded"
    return {
        "required_sinr_db": required,
        "margin_db": round(margin, 2),
        "probability": round(probability, 4),
        "percent": round(probability * 100.0, 2),
        "state": state,
    }


def physical_consistency_check(link: LinkConfigModel, dist_m: float, loss: dict[str, Any], signal_dbm: float, noise_dbm: float, interference_dbm: float, overlaps: list[float], delay_ms: float, doppler_hz: float) -> dict[str, Any]:
    checks = {
        "positive_distance": dist_m > 0,
        "positive_frequency": link.center_freq_hz > 0,
        "positive_bandwidth": link.bandwidth_hz > 0,
        "loss_not_below_fspl": loss["total_loss_db"] >= loss["free_space_loss_db"],
        "finite_power_terms": all(math.isfinite(value) for value in [signal_dbm, noise_dbm, interference_dbm]),
        "spectrum_overlap_bounds": all(0.0 <= value <= 1.0 for value in overlaps),
        "nonnegative_delay": delay_ms >= 0,
        "doppler_within_orbital_bound": abs(doppler_hz) <= link.center_freq_hz * 0.002,
        "signal_power_bound": -240.0 <= signal_dbm <= link.tx_power_dbm + 95.0,
        "interference_power_bound": interference_dbm <= 120.0,
        "geometry_reachable": dist_m / 1000.0 <= (20_000.0 if link.link_type == LinkType.ISL else 80_000.0),
    }
    checks = {name: bool(passed) for name, passed in checks.items()}
    violations = [name for name, passed in checks.items() if not passed]
    return {"passed": not violations, "violations": violations, "checks": checks}


class PropagationEngine:
    """Compute link budget, propagation loss and SINR."""

    def __init__(self, orbit: OrbitEngine, jammer_engine: JammerEngine):
        self.orbit = orbit
        self.jammer_engine = jammer_engine

    def compute_link_state(self, link: LinkConfigModel, when, source_pos: dict | None = None,
                           target_pos: dict | None = None, *, civil: MultiBandSnapshot | None = None) -> LinkState:
        if civil is not None:
            if (link.link_type != LinkType.SGL or civil.link_id != link.id
                    or civil.station_id != link.target_id or civil.timestamp != when):
                raise ValueError("civil budget does not match the link or time step")
            if civil.status != "valid":
                return LinkState(
                    link_id=link.id, link_type=link.link_type, source_id=link.source_id,
                    target_id=link.target_id, visible=False, center_freq_hz=link.center_freq_hz,
                    bandwidth_hz=link.bandwidth_hz, confidence=0,
                    link_budget={"model": "civil_multiband", "status": civil.status},
                )
        if source_pos is None:
            source_pos = self.orbit.propagate(link.source_id, when)
        if link.link_type == LinkType.SGL:
            gs = self.orbit.ground_stations.get(link.target_id)
            if gs is None:
                return LinkState(link_id=link.id, link_type=link.link_type, source_id=link.source_id, target_id=link.target_id, visible=False)
            target_pos = {
                "ecef_m": _ecef_from_latlon(gs.latitude, gs.longitude, gs.altitude_m).tolist(),
                "latitude": gs.latitude,
                "longitude": gs.longitude,
                "altitude_m": gs.altitude_m,
                "velocity_m_s": 0,
            }
        elif target_pos is None:
            target_pos = self.orbit.propagate(link.target_id, when)

        geom = self.orbit.link_geometry(source_pos, target_pos, link.center_freq_hz)
        if not geom["visible"]:
            return LinkState(link_id=link.id, link_type=link.link_type, source_id=link.source_id, target_id=link.target_id, visible=False)

        elevation = self.orbit._elevation_deg(
            source_pos["latitude"], source_pos["longitude"], source_pos["altitude_m"],
            target_pos["latitude"], target_pos["longitude"], target_pos["altitude_m"],
        ) if link.link_type == LinkType.SGL else 90.0
        dist_m = geom["range_km"] * 1000.0
        loss = total_propagation_loss(dist_m, link.center_freq_hz, elevation, link.link_type)
        tx_gain = 34.0 if link.link_type == LinkType.ISL else 36.0
        rx_gain = 30.0 if link.link_type == LinkType.ISL else 24.0
        if civil is not None:
            # Already propagated and filtered. Only use the centre-frequency loss as metadata.
            if not civil.signal_mw or civil.interference_mw is None or civil.sinr_db is None:
                raise ValueError("incomplete civil budget")
            rx_power = 10 * math.log10(civil.signal_mw)
            noise_dbm = 10 * math.log10(civil.noise_mw)
            intf_mw = civil.interference_mw
            intf_dbm = civil.interference_dbm if civil.interference_dbm is not None else -999.0
            sinr_db = civil.sinr_db
            service_degradation = 0.0
            active_jammers, overlaps = [], []
        else:
            rx_power = link.tx_power_dbm + tx_gain + rx_gain - loss["total_loss_db"]

            import numpy as np
            rx_ecef = np.array(target_pos["ecef_m"])
            if hasattr(self.jammer_engine, "total_interference_details"):
                intf_dbm, active_jammers = self.jammer_engine.total_interference_details(rx_ecef, link.center_freq_hz, link.bandwidth_hz, when)
            else:
                intf_dbm, jammer_ids = self.jammer_engine.total_interference_dbm(rx_ecef, link.center_freq_hz, link.bandwidth_hz, when)
                active_jammers = [{"id": item, "overlap": 1.0} for item in jammer_ids]
            overlaps = [float(item.get("overlap", 0.0)) for item in active_jammers]

            noise_dbm = BOLTZMANN_NOISE_DBM_HZ + 10.0 * math.log10(max(link.bandwidth_hz, 1.0)) + DEFAULT_NOISE_FIGURE_DB
            signal_mw = dbm_to_mw(rx_power)
            noise_mw = dbm_to_mw(noise_dbm)
            intf_mw = dbm_to_mw(intf_dbm) if intf_dbm > -250 else 0.0
            denominator_dbm = mw_to_dbm(noise_mw + intf_mw)
            service_degradation = sum(float(item.get("service_degradation_db", 0.0)) for item in active_jammers[:6])
            sinr_db = rx_power - denominator_dbm - service_degradation
        snr_db = rx_power - noise_dbm
        inr_db = intf_dbm - noise_dbm if intf_mw > 0 else -120.0
        ber = ber_from_sinr(sinr_db, link.modulation)
        capacity = capacity_mbps(link.bandwidth_hz, sinr_db)
        availability = link_availability(sinr_db, link.modulation, active_jammers)
        consistency = physical_consistency_check(link, dist_m, loss, rx_power, noise_dbm, intf_dbm, overlaps, geom["delay_ms"], geom["doppler_hz"])
        performance = {
            "snr_db": round(snr_db, 2),
            "sinr_db": round(sinr_db, 2),
            "inr_db": round(inr_db, 2),
            "ber": ber,
            "capacity_mbps": capacity,
            "availability_percent": availability["percent"],
            "received_signal_dbm": round(rx_power, 2),
            "noise_power_dbm": round(noise_dbm, 2),
            "multi_source_interference_dbm": round(intf_dbm, 2),
        }
        budget = {
            "tx_power_dbm": link.tx_power_dbm,
            "tx_antenna_gain_dbi": tx_gain,
            "rx_antenna_gain_dbi": rx_gain,
            "received_signal_dbm": round(rx_power, 2),
            "noise_power_dbm": round(noise_dbm, 2),
            "interference_power_dbm": round(intf_dbm, 2),
        }

        if civil is not None:
            budget.update(model="civil_multiband", status=civil.status,
                          desired_emission_id=civil.desired_emission_id,
                          equivalent_bandwidth_hz=civil.equivalent_bandwidth_hz,
                          interference_mw=civil.interference_mw)

        return LinkState(
            link_id=link.id,
            link_type=link.link_type,
            source_id=link.source_id,
            target_id=link.target_id,
            visible=True,
            center_freq_hz=link.center_freq_hz,
            bandwidth_hz=link.bandwidth_hz,
            range_km=geom["range_km"],
            elevation_deg=elevation,
            doppler_hz=geom["doppler_hz"],
            propagation_delay_ms=geom["delay_ms"],
            rx_power_dbm=rx_power,
            interference_power_dbm=intf_dbm,
            sinr_db=sinr_db,
            risk_level=sinr_to_risk(sinr_db),
            confidence=1.0,
            snr_db=snr_db,
            inr_db=inr_db,
            noise_power_dbm=noise_dbm,
            ber=ber,
            capacity_mbps=capacity,
            availability=availability,
            service_degradation_db=service_degradation,
            propagation_loss=loss,
            link_budget=budget,
            performance_metrics=performance,
            physical_consistency=consistency,
            active_jammers=active_jammers[:4],
        )

