"""Multi-source electromagnetic jammer modeling."""

from __future__ import annotations

import math
from datetime import datetime

from app.models.schemas import JammerModel, JammingStyle


def jammer_position_at(jammer: JammerModel, when: datetime) -> tuple[float, float, float]:
    if not jammer.trajectory:
        return jammer.latitude, jammer.longitude, jammer.altitude_m
    # Linear interpolation along trajectory waypoints
    ts = when.timestamp()
    best = (jammer.latitude, jammer.longitude, jammer.altitude_m)
    for wp in jammer.trajectory:
        try:
            from datetime import datetime as dt
            t = dt.fromisoformat(wp["time"].replace("Z", "+00:00")).timestamp()
            if t <= ts:
                best = (wp["latitude"], wp["longitude"], wp.get("altitude_m", 0))
        except (KeyError, ValueError):
            continue
    return best


def effective_jamming_bandwidth(style: JammingStyle, configured_bw: float) -> float:
    factors = {
        JammingStyle.CO_CHANNEL: 1.0,
        JammingStyle.ADJACENT_CHANNEL: 0.3,
        JammingStyle.BARRAGE: 2.0,
        JammingStyle.NARROWBAND_SPOT: 0.05,
        JammingStyle.SWEEP: 1.5,
        JammingStyle.PULSE: 0.5,
        JammingStyle.DECEPTIVE: 0.2,
        JammingStyle.NOISE: 1.0,
        JammingStyle.BURST_COLLISION: 0.8,
    }
    return configured_bw * factors.get(style, 1.0)


class JammerEngine:
    """Compute jammer contribution at receiver."""

    def __init__(self, jammers: list[JammerModel]):
        self.jammers = jammers

    def jammer_ecef(self, jammer: JammerModel, when: datetime):
        import numpy as np
        lat, lon, alt = jammer_position_at(jammer, when)
        lat_r, lon_r = math.radians(lat), math.radians(lon)
        r = 6371000 + alt
        return np.array([
            r * math.cos(lat_r) * math.cos(lon_r),
            r * math.cos(lat_r) * math.sin(lon_r),
            r * math.sin(lat_r),
        ])

    def interference_power_dbm(
        self,
        jammer: JammerModel,
        rx_ecef,
        link_freq_hz: float,
        link_bw_hz: float,
        when: datetime,
    ) -> float:
        """Received jamming power at receiver (simplified)."""
        import numpy as np
        j_ecef = self.jammer_ecef(jammer, when)
        dist_m = max(np.linalg.norm(rx_ecef - j_ecef), 1.0)
        dist_km = dist_m / 1000

        # Free space path loss
        fspl = 20 * math.log10(dist_m) + 20 * math.log10(jammer.center_freq_hz) - 147.55

        # Frequency coupling
        eff_bw = effective_jamming_bandwidth(jammer.jamming_style, jammer.bandwidth_hz)
        freq_offset = abs(jammer.center_freq_hz - link_freq_hz)
        if jammer.jamming_style.value == "sweep":
            freq_coupling_db = -3  # sweep covers band
        elif freq_offset > (eff_bw + link_bw_hz) / 2:
            freq_coupling_db = -40
        elif freq_offset < link_bw_hz * 0.1:
            freq_coupling_db = 0
        else:
            freq_coupling_db = -10 * (freq_offset / link_bw_hz)

        style_gain = {
            "co_channel": 0, "barrage": 3, "deceptive": -5,
            "pulse": -8, "noise": -2, "narrowband_spot": -15 if freq_offset > link_bw_hz else 0,
        }.get(jammer.jamming_style.value, -5)

        rx_power = (
            jammer.tx_power_dbm + jammer.antenna_gain_dbi
            - fspl + freq_coupling_db + style_gain
        )
        return rx_power


    @staticmethod
    def spectrum_overlap_fraction(link_freq_hz: float, link_bw_hz: float, jammer_freq_hz: float, jammer_bw_hz: float, style: JammingStyle) -> float:
        link_min = link_freq_hz - link_bw_hz / 2
        link_max = link_freq_hz + link_bw_hz / 2
        jam_min = jammer_freq_hz - jammer_bw_hz / 2
        jam_max = jammer_freq_hz + jammer_bw_hz / 2
        overlap = max(0.0, min(link_max, jam_max) - max(link_min, jam_min))
        direct = min(1.0, overlap / max(link_bw_hz, 1.0))
        if direct > 0:
            return direct
        gap = max(0.0, max(link_min, jam_min) - min(link_max, jam_max))
        guard = max(link_bw_hz, jammer_bw_hz)
        if style == JammingStyle.ADJACENT_CHANNEL:
            return max(0.0, min(0.35, 0.35 * (1.0 - gap / max(guard, 1.0))))
        if style in {JammingStyle.BARRAGE, JammingStyle.SWEEP, JammingStyle.BURST_COLLISION}:
            return max(0.0, min(0.2, 0.2 * (1.0 - gap / max(guard * 2, 1.0))))
        return 0.0

    @staticmethod
    def _style_gain_db(style: JammingStyle) -> float:
        return {
            JammingStyle.CO_CHANNEL: 5.5,
            JammingStyle.ADJACENT_CHANNEL: -4.5,
            JammingStyle.BARRAGE: 2.0,
            JammingStyle.NARROWBAND_SPOT: 4.0,
            JammingStyle.SWEEP: -1.5,
            JammingStyle.PULSE: 2.8,
            JammingStyle.DECEPTIVE: 1.5,
            JammingStyle.NOISE: 0.5,
            JammingStyle.BURST_COLLISION: 2.2,
        }.get(style, 0.0)

    @staticmethod
    def _service_degradation_db(jammer: JammerModel) -> float:
        if jammer.jamming_style == JammingStyle.DECEPTIVE:
            return 3.5
        if jammer.jamming_style == JammingStyle.BURST_COLLISION:
            return 1.8
        return 0.0

    def interference_detail(self, jammer: JammerModel, rx_ecef, link_freq_hz: float, link_bw_hz: float, when: datetime) -> dict:
        import numpy as np
        j_ecef = self.jammer_ecef(jammer, when)
        dist_m = max(np.linalg.norm(rx_ecef - j_ecef), 1.0)
        dist_km = dist_m / 1000.0

        # Respect action_radius_km if set — jammer has no effect beyond this range
        if jammer.action_radius_km is not None and dist_km > jammer.action_radius_km:
            return {"id": jammer.id, "rx_power_dbm": -999.0, "overlap": 0.0,
                    "distance_km": round(dist_km, 3),
                    "action_radius_km": jammer.action_radius_km, "suppressed": True}

        # Earth-horizon blockage: ground/air/ship jammers can't affect receivers over the horizon
        if jammer.source_type.value not in ("space", "natural"):
            try:
                rx_r = float(np.linalg.norm(rx_ecef))
                rx_alt_m = max(rx_r - 6371000.0, 0.0)
            except Exception:
                rx_alt_m = 0.0
            jam_horizon_km = 3.57 * (math.sqrt(max(jammer.altitude_m, 0.0)) + math.sqrt(max(rx_alt_m, 0.0)))
            if dist_km > jam_horizon_km + 300.0:
                return {"id": jammer.id, "rx_power_dbm": -999.0, "overlap": 0.0,
                        "distance_km": round(dist_km, 3), "suppressed": True,
                        "reason": "earth_blockage"}
        eff_bw = effective_jamming_bandwidth(jammer.jamming_style, jammer.bandwidth_hz)
        overlap = self.spectrum_overlap_fraction(link_freq_hz, link_bw_hz, jammer.center_freq_hz, eff_bw, jammer.jamming_style)
        if overlap <= 0:
            return {"id": jammer.id, "rx_power_dbm": -999.0, "overlap": 0.0}
        fspl = 20 * math.log10(dist_m) + 20 * math.log10(max(link_freq_hz, 1.0)) - 147.55
        activity_factor = 0.35 if jammer.jamming_style == JammingStyle.PULSE else 1.0
        if jammer.jamming_style == JammingStyle.BURST_COLLISION:
            activity_factor = 0.5
        rx_power = (
            jammer.tx_power_dbm
            + jammer.antenna_gain_dbi
            + self._style_gain_db(jammer.jamming_style)
            - fspl
            + 10 * math.log10(max(overlap, 0.02))
            + 10 * math.log10(activity_factor)
        )
        lat, lon, alt = jammer_position_at(jammer, when)
        return {
            "id": jammer.id,
            "name": jammer.name,
            "type": jammer.source_type.value,
            "mode": jammer.jamming_style.value,
            "rx_power_dbm": round(rx_power, 2),
            "overlap": round(overlap, 3),
            "center_freq_hz": jammer.center_freq_hz,
            "bandwidth_hz": jammer.bandwidth_hz,
            "effective_bandwidth_hz": eff_bw,
            "distance_km": round(dist_m / 1000.0, 3),
            "activity_factor": activity_factor,
            "service_degradation_db": self._service_degradation_db(jammer),
            "standardized_parameters": {
                "space_position": {"latitude": lat, "longitude": lon, "altitude_m": alt},
                "motion_trajectory": jammer.trajectory,
                "transmit_power_dbm": jammer.tx_power_dbm,
                "working_frequency_hz": jammer.center_freq_hz,
                "interference_bandwidth_hz": jammer.bandwidth_hz,
                "effective_bandwidth_hz": eff_bw,
                "antenna_gain_dbi": jammer.antenna_gain_dbi,
                "antenna_pattern": jammer.antenna_pattern,
                "polarization": jammer.polarization,
                "active_time_window": jammer.active_time_window,
                "spatial_action_radius_km": jammer.action_radius_km,
            },
        }

    def total_interference_details(self, rx_ecef, link_freq_hz: float, link_bw_hz: float, when: datetime) -> tuple[float, list[dict]]:
        active_jammers = []
        linear_sum = 0.0
        for jammer in self.jammers:
            detail = self.interference_detail(jammer, rx_ecef, link_freq_hz, link_bw_hz, when)
            p_dbm = detail["rx_power_dbm"]
            if p_dbm > -120:
                linear_sum += 10 ** (p_dbm / 10)
                active_jammers.append(detail)
        if linear_sum <= 0:
            return -999.0, []
        return 10 * math.log10(linear_sum), active_jammers
    def total_interference_dbm(self, rx_ecef, link_freq_hz: float, link_bw_hz: float,
                               when: datetime) -> tuple[float, list[str]]:
        """Combine multiple jammers (power sum in linear domain)."""
        import numpy as np
        active_jammers = []
        linear_sum = 0.0
        for jammer in self.jammers:
            p_dbm = self.interference_power_dbm(jammer, rx_ecef, link_freq_hz, link_bw_hz, when)
            if p_dbm > -120:
                linear_sum += 10 ** (p_dbm / 10)
                active_jammers.append(jammer.id)
        if linear_sum <= 0:
            return -999.0, []
        total_dbm = 10 * math.log10(linear_sum)
        return total_dbm, active_jammers


