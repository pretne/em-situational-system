"""Short-horizon situational prediction using orbit extrapolation and historical trends."""

from __future__ import annotations

from datetime import datetime, timedelta

import numpy as np

from app.models.schemas import LinkState, ScenarioConfig, SituationalSnapshot
from app.services.orbit import OrbitEngine
from app.services.propagation import PropagationEngine


class PredictionEngine:
    """Predict future link/SINR states for 30s~10min horizons."""

    HORIZONS = [30, 60, 300, 600]

    def __init__(self, orbit: OrbitEngine, propagation: PropagationEngine, scenario: ScenarioConfig):
        self.orbit = orbit
        self.propagation = propagation
        self.scenario = scenario

    def predict(
        self,
        current_time: datetime,
        horizon_sec: int,
        history: list[SituationalSnapshot],
        link_ids: list[str] | None = None,
        method: str = "auto",
    ) -> dict:
        horizon_sec = min(max(horizon_sec, 30), 600)
        future_time = current_time + timedelta(seconds=horizon_sec)

        # Orbit-based extrapolation for future link states
        from app.services.situational import SituationalEngine
        sit = SituationalEngine(self.orbit, self.propagation, self.scenario)
        future_snap = sit.generate(future_time)

        requested_method = method or "auto"
        use_graph = requested_method == "dynamic_graph_trend" or (requested_method == "auto" and len(history) >= 4)
        method_used = "dynamic_graph_trend" if use_graph and len(history) >= 3 else "orbit_extrapolation+historical_trend"
        fallback_reason = "" if method_used == "dynamic_graph_trend" else "历史快照不足或未请求动态图预测，使用轨道外推与趋势模型。"

        # Deterministic trend from recent snapshots (not a trained neural model).
        trend = self._temporal_trend(history, link_ids)
        graph_adjustment = self._dynamic_graph_adjustment(history, horizon_sec, link_ids) if method_used == "dynamic_graph_trend" else {}
        graph_features = self._graph_features(history, future_snap, horizon_sec)

        predictions = []
        for link in future_snap.links:
            if link_ids and link.link_id not in link_ids:
                continue
            if not link.visible:
                continue
            trend_adj = trend.get(link.link_id, 0)
            graph_adj = graph_adjustment.get(link.link_id, 0.0)
            pred_sinr = link.sinr_db + trend_adj + graph_adj
            confidence = self._confidence(history, horizon_sec)
            if method_used == "dynamic_graph_trend":
                confidence = round(min(0.96, confidence + 0.04), 2)
            predictions.append({
                "link_id": link.link_id,
                "current_sinr_db": self._current_sinr(history, link.link_id),
                "predicted_sinr_db": pred_sinr,
                "predicted_risk_level": self._sinr_risk(pred_sinr),
                "prediction_confidence": confidence,
                "horizon_sec": horizon_sec,
                "predicted_time": future_time.isoformat(),
                "trend_adjustment_db": round(float(trend_adj), 3),
                "graph_adjustment_db": round(float(graph_adj), 3),
            })

        high_risk = sorted(predictions, key=lambda x: x["predicted_sinr_db"])[:10]
        freq_risk = self._freq_risk_forecast(future_snap)

        return {
            "horizon_sec": horizon_sec,
            "predicted_time": future_time.isoformat(),
            "link_predictions": predictions[:50],
            "high_risk_links": high_risk,
            "high_risk_frequencies_hz": freq_risk,
            "overall_confidence": self._confidence(history, horizon_sec),
            "method": "orbit_extrapolation+historical_trend",
            "method_requested": requested_method,
            "method_used": method_used,
            "fallback_reason": fallback_reason,
            "graph_features": graph_features,
            "risk_transition": self._risk_transition(history, predictions, horizon_sec),
        }


    def _dynamic_graph_adjustment(self, history: list[SituationalSnapshot], horizon_sec: int, link_ids) -> dict[str, float]:
        recent = history[-6:]
        if len(recent) < 3:
            return {}
        values: dict[str, list[float]] = {}
        degrees: dict[str, list[int]] = {}
        jammer_hits: dict[str, list[int]] = {}
        for snap in recent:
            degree_counter = {}
            for link in snap.links:
                if link.visible:
                    degree_counter[link.source_id] = degree_counter.get(link.source_id, 0) + 1
                    degree_counter[link.target_id] = degree_counter.get(link.target_id, 0) + 1
            for link in snap.links:
                if link_ids and link.link_id not in link_ids:
                    continue
                if not link.visible:
                    continue
                values.setdefault(link.link_id, []).append(float(link.sinr_db))
                degrees.setdefault(link.link_id, []).append(degree_counter.get(link.source_id, 0) + degree_counter.get(link.target_id, 0))
                jammer_hits.setdefault(link.link_id, []).append(len(link.active_jammers))
        horizon_scale = min(max(horizon_sec / 60.0, 0.5), 6.0)
        adjustments = {}
        for link_id, series in values.items():
            if len(series) < 2:
                continue
            slope = (series[-1] - series[0]) / max(len(series) - 1, 1)
            degree_pressure = (degrees.get(link_id, [0])[-1] - min(degrees.get(link_id, [0]))) * -0.08
            jammer_pressure = max(jammer_hits.get(link_id, [0])) * -0.25
            adjustments[link_id] = max(-4.0, min(4.0, slope * horizon_scale + degree_pressure + jammer_pressure))
        return adjustments

    @staticmethod
    def _graph_features(history: list[SituationalSnapshot], future_snap: SituationalSnapshot, horizon_sec: int) -> dict:
        visible = [link for link in future_snap.links if link.visible]
        nodes = set()
        freq_bins = set()
        active_jammer_links = 0
        degree_counter = {}
        for link in visible:
            nodes.update([link.source_id, link.target_id])
            degree_counter[link.source_id] = degree_counter.get(link.source_id, 0) + 1
            degree_counter[link.target_id] = degree_counter.get(link.target_id, 0) + 1
            if link.center_freq_hz:
                freq_bins.add(round(link.center_freq_hz / 1e9, 1))
            if link.active_jammers:
                active_jammer_links += 1
        avg_degree = sum(degree_counter.values()) / max(len(degree_counter), 1)
        return {
            "horizon_sec": horizon_sec,
            "history_snapshots": len(history),
            "node_count": len(nodes),
            "visible_edge_count": len(visible),
            "average_degree": round(avg_degree, 3),
            "frequency_bin_count": len(freq_bins),
            "active_jammer_link_count": active_jammer_links,
        }

    @staticmethod
    def _risk_transition(history: list[SituationalSnapshot], predictions: list[dict], horizon_sec: int) -> dict:
        if not history:
            return {"horizon_sec": horizon_sec, "items": []}
        current = {link.link_id: link for link in history[-1].links if link.visible}
        items = []
        for pred in predictions[:30]:
            old = current.get(pred.get("link_id"))
            if not old:
                continue
            current_rank = {"normal": 0, "mild": 1, "moderate": 2, "severe": 3, "unavailable": 4}.get(old.risk_level.value, 0)
            future_rank = {"normal": 0, "mild": 1, "moderate": 2, "severe": 3, "unavailable": 4}.get(pred.get("predicted_risk_level"), 0)
            if future_rank != current_rank:
                items.append({
                    "link_id": pred.get("link_id"),
                    "from_risk_level": old.risk_level.value,
                    "to_risk_level": pred.get("predicted_risk_level"),
                    "risk_delta": future_rank - current_rank,
                    "delta_sinr_db": round(float(pred.get("predicted_sinr_db", 0.0)) - float(old.sinr_db), 2),
                })
        items.sort(key=lambda item: item["risk_delta"], reverse=True)
        return {"horizon_sec": horizon_sec, "items": items[:10]}

    def _temporal_trend(self, history: list[SituationalSnapshot], link_ids) -> dict:
        if len(history) < 3:
            return {}
        recent = history[-5:]
        trends = {}
        for snap in recent:
            for link in snap.links:
                if link_ids and link.link_id not in link_ids:
                    continue
                trends.setdefault(link.link_id, []).append(link.sinr_db)
        result = {}
        for lid, values in trends.items():
            if len(values) >= 2:
                result[lid] = (values[-1] - values[0]) / len(values)
        return result

    @staticmethod
    def _current_sinr(history: list[SituationalSnapshot], link_id: str) -> float:
        if not history:
            return 0
        for link in history[-1].links:
            if link.link_id == link_id:
                return link.sinr_db
        return 0

    @staticmethod
    def _confidence(history: list[SituationalSnapshot], horizon_sec: int) -> float:
        base = 0.9 - (horizon_sec / 600) * 0.4
        data_bonus = min(len(history) / 20, 0.1)
        return round(min(0.95, max(0.3, base + data_bonus)), 2)

    @staticmethod
    def _sinr_risk(sinr_db: float) -> str:
        from app.services.propagation import sinr_to_risk
        return sinr_to_risk(sinr_db).value

    @staticmethod
    def _freq_risk_forecast(snap: SituationalSnapshot) -> list[float]:
        bad_links = [l for l in snap.links if l.visible and l.sinr_db < 10]
        freqs = list({l.center_freq_hz for l in bad_links if l.center_freq_hz > 0})
        return sorted(freqs)[:5]
