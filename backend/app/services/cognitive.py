"""频谱态势认知决策支撑层。"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from app.config import settings
from app.models.schemas import ForecastRequest, SituationalSnapshot
from app.services.knowledge import load_rules
from app.services.llm_gateway import LLMGateway


RISK_ORDER = {"normal": 0, "mild": 1, "moderate": 2, "severe": 3, "unavailable": 4}
RISK_LABELS = {"normal": "正常", "mild": "轻微", "moderate": "中等", "severe": "严重", "unavailable": "不可用"}
ATTRIBUTION_STATUS_LABELS = {
    "ok": "已完成",
    "empty": "无高风险目标",
    "inconclusive": "证据不足",
}



def _risk_from_sinr(sinr_db: float) -> str:
    if sinr_db < 0:
        return "unavailable"
    if sinr_db < 5:
        return "severe"
    if sinr_db < 10:
        return "moderate"
    if sinr_db < 15:
        return "mild"
    return "normal"


def _risk_label(level: str) -> str:
    return RISK_LABELS.get(str(level), str(level))


def _risk_score(level: str) -> int:
    return RISK_ORDER.get(str(level), 0)


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        result = float(value)
        if math.isfinite(result):
            return result
    except (TypeError, ValueError):
        pass
    return default


class CognitiveEngine:
    """生成可解释的 RAG、反事实推演和决策建议载荷。"""

    def __init__(self, graph_path: Path | None = None):
        self.graph_path = graph_path or settings.data_dir / "knowledge" / "spectrum_graph_v0.json"

    def load_graph(self) -> dict[str, Any]:
        if not self.graph_path.exists():
            return {"version": "missing", "rag_records": [], "relations": []}
        with open(self.graph_path, encoding="utf-8") as handle:
            return json.load(handle)

    def retrieve(self, query: str = "", limit: int = 8) -> list[dict[str, Any]]:
        text = (query or "").lower()
        records: list[dict[str, Any]] = []
        graph = self.load_graph()
        for item in graph.get("rag_records", []):
            haystack = " ".join([item.get("id", ""), item.get("title", ""), item.get("summary", ""), " ".join(item.get("tags", []))]).lower()
            score = sum(1 for token in text.replace("/", " ").replace("-", " ").split() if token and token in haystack)
            if score or not text:
                records.append({"source": "spectrum_graph", "score": score, **item})
        rules = load_rules()
        for category, values in rules.items():
            if not isinstance(values, list):
                continue
            for item in values:
                haystack = json.dumps(item, ensure_ascii=False).lower()
                score = sum(1 for token in text.replace("/", " ").replace("-", " ").split() if token and token in haystack)
                # Always include rules if query is generic or matches common keywords
                if score or any(key in text for key in ["risk", "sinr", "spectrum", "what", "recommend", "forecast", "physics", "decision", "explain", "attribution", "report", "counterfactual", "evidence", "conflict", "jammer", "link", "interfer"]):
                    records.append({"source": f"rules:{category}", "score": score, **item})
        records.sort(key=lambda item: item.get("score", 0), reverse=True)
        # Always return at least some rules even for zero-match queries
        if not records:
            for category, values in rules.items():
                if not isinstance(values, list):
                    continue
                for item in values[:2]:
                    records.append({"source": f"rules:{category}", "score": 0, **item})
        return [{k: v for k, v in item.items() if k != "score"} for item in records[:limit]]

    def snapshot_graph_facts(self, snapshot: SituationalSnapshot, limit: int = 80) -> list[dict[str, Any]]:
        facts: list[dict[str, Any]] = []
        for jammer in snapshot.jammers[:limit]:
            facts.append({"type": "jammer", "id": jammer.get("id"), "style": jammer.get("jamming_style"), "center_freq_hz": jammer.get("center_freq_hz")})
        for link in self._visible_links(snapshot)[:limit]:
            facts.append({
                "type": "link",
                "id": link.link_id,
                "source_id": link.source_id,
                "target_id": link.target_id,
                "risk_level": link.risk_level.value,
                "risk_level_label": _risk_label(link.risk_level.value),
                "center_freq_hz": link.center_freq_hz,
                "sinr_db": round(link.sinr_db, 2),
            })
        for item in snapshot.spectrum_resources.get("risk_explanations", [])[:limit]:
            facts.append({"type": "risk_event", "link_id": item.get("link_id"), "reasons": item.get("reasons", []), "risk_level": item.get("risk_level")})
        return facts[:limit]

    @staticmethod
    def _visible_links(snapshot: SituationalSnapshot) -> list[Any]:
        return [link for link in snapshot.links if link.visible]

    def _select_link(self, snapshot: SituationalSnapshot, payload: dict[str, Any]) -> Any | None:
        link_id = payload.get("link_id") or payload.get("target_id")
        visible = self._visible_links(snapshot)
        if link_id:
            for link in snapshot.links:
                if link.link_id == link_id:
                    return link
        high_risk = sorted(visible, key=lambda link: (_risk_score(link.risk_level.value) * -1, link.sinr_db))
        return high_risk[0] if high_risk else (snapshot.links[0] if snapshot.links else None)

    def _link_evidence(self, link: Any) -> dict[str, Any]:
        return {
            "type": "link_evidence",
            "link_id": link.link_id,
            "link_type": link.link_type.value,
            "source_id": link.source_id,
            "target_id": link.target_id,
            "visible": link.visible,
            "risk_level": link.risk_level.value,
            "risk_level_label": _risk_label(link.risk_level.value),
            "sinr_db": round(link.sinr_db, 2),
            "snr_db": round(link.snr_db, 2),
            "inr_db": round(link.inr_db, 2),
            "center_freq_hz": link.center_freq_hz,
            "bandwidth_hz": link.bandwidth_hz,
            "capacity_mbps": round(link.capacity_mbps, 3),
            "availability": link.availability,
            "active_jammers": link.active_jammers[:5],
            "physical_consistency": link.physical_consistency,
        }

    def explain(self, snapshot: SituationalSnapshot, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        payload = payload or {}
        link = self._select_link(snapshot, payload)
        if not link:
            return {"status": "empty", "answer": "当前没有可用于认知解释的链路。", "evidence_chain": [], "knowledge": []}
        risk_explanations = snapshot.spectrum_resources.get("risk_explanations", [])
        reason = next((item for item in risk_explanations if item.get("link_id") == link.link_id), {})
        conflicts = reason.get("conflicts") or [
            item for item in snapshot.spectrum_resources.get("conflicts", [])
            if link.link_id in {item.get("link_id"), item.get("left_link_id"), item.get("right_link_id")}
        ][:3]
        evidence_chain = [
            self._link_evidence(link),
            {"type": "risk_reason", "link_id": link.link_id, "reasons": reason.get("reasons", []), "conflicts": conflicts[:3]},
            {"type": "physics_guardrail", "rules": ["SINR 阈值分级", "频谱重叠冲突分析", "物理一致性校验"], "passed": link.physical_consistency.get("passed", True)},
        ]
        if link.active_jammers:
            evidence_chain.append({"type": "dominant_jammer", "items": link.active_jammers[:3]})
        query = f"{link.link_id} {link.risk_level.value} sinr spectrum physics decision"
        knowledge = self.retrieve(query, limit=6)
        answer = (
            f"链路 {link.link_id} 当前风险等级为 {_risk_label(link.risk_level.value)}，SINR={link.sinr_db:.2f} dB。"
            f"该结论引用确定性的链路预算、活跃干扰源证据和频谱冲突记录；"
            f"认知层只负责解释、推演和候选建议，不直接执行改频、波束控制或链路重构。"
        )
        return {
            "status": "ok",
            "timestamp": snapshot.timestamp.isoformat(),
            "scenario_id": snapshot.scenario_id,
            "target": {"link_id": link.link_id, "risk_level": link.risk_level.value, "risk_level_label": _risk_label(link.risk_level.value)},
            "answer": answer,
            "evidence_chain": evidence_chain,
            "knowledge": knowledge,
            "graph_facts": self.snapshot_graph_facts(snapshot, limit=40),
            "guardrails": {
                "llm_role": "explanation_and_decision_support_only",
                "llm_role_label": "仅用于解释与决策支撑",
                "deterministic_sources": ["PropagationEngine", "SpectrumResource", "RiskEngine"],
                "no_direct_control": True,
            },
        }

    def _counterfactual_links(self, snapshot: SituationalSnapshot, payload: dict[str, Any]) -> list[dict[str, Any]]:
        selected_id = payload.get("link_id")
        jammer_id = payload.get("jammer_id")
        power_delta_db = _safe_float(payload.get("jammer_power_delta_db"), 0.0)
        freq_shift_hz = _safe_float(payload.get("frequency_shift_hz"), _safe_float(payload.get("freq_shift_hz"), 0.0))
        links = [link for link in self._visible_links(snapshot) if not selected_id or link.link_id == selected_id]
        if not links:
            links = self._visible_links(snapshot)[:20]
        results = []
        for link in links[:80]:
            affected = False
            jammer_ids = [item.get("id") for item in link.active_jammers if item.get("id")]
            if power_delta_db and (not jammer_id or jammer_id in jammer_ids):
                affected = True
            adjusted_sinr = float(link.sinr_db)
            if affected:
                adjusted_sinr -= power_delta_db
            if freq_shift_hz and link.center_freq_hz:
                moved_overlap = self._frequency_shift_effect(snapshot, link.link_id, link.center_freq_hz + freq_shift_hz, link.bandwidth_hz)
                current_overlap = self._frequency_shift_effect(snapshot, link.link_id, link.center_freq_hz, link.bandwidth_hz)
                adjusted_sinr += max(-6.0, min(8.0, (current_overlap - moved_overlap) * 8.0))
            new_risk = _risk_from_sinr(adjusted_sinr)
            if affected or freq_shift_hz or _risk_score(new_risk) != _risk_score(link.risk_level.value):
                results.append({
                    "link_id": link.link_id,
                    "baseline_sinr_db": round(link.sinr_db, 2),
                    "counterfactual_sinr_db": round(adjusted_sinr, 2),
                    "delta_sinr_db": round(adjusted_sinr - link.sinr_db, 2),
                    "baseline_risk_level": link.risk_level.value,
                    "baseline_risk_label": _risk_label(link.risk_level.value),
                    "counterfactual_risk_level": new_risk,
                    "counterfactual_risk_label": _risk_label(new_risk),
                    "risk_delta": _risk_score(new_risk) - _risk_score(link.risk_level.value),
                    "center_freq_hz": link.center_freq_hz,
                    "candidate_freq_hz": link.center_freq_hz + freq_shift_hz if freq_shift_hz and link.center_freq_hz else None,
                    "affected_jammers": jammer_ids,
                })
        return sorted(results, key=lambda item: (item["risk_delta"], -item["delta_sinr_db"]), reverse=True)

    @staticmethod
    def _overlap_fraction(left: tuple[float, float], right: tuple[float, float]) -> float:
        overlap = max(0.0, min(left[1], right[1]) - max(left[0], right[0]))
        return min(1.0, overlap / max(left[1] - left[0], 1.0))

    def _frequency_shift_effect(self, snapshot: SituationalSnapshot, link_id: str, center_hz: float, bandwidth_hz: float) -> float:
        left = (center_hz - bandwidth_hz / 2.0, center_hz + bandwidth_hz / 2.0)
        effect = 0.0
        for conflict in snapshot.spectrum_resources.get("conflicts", []):
            ids = {conflict.get("link_id"), conflict.get("left_link_id"), conflict.get("right_link_id")}
            if link_id not in ids:
                continue
            rng = conflict.get("freq_range_hz")
            if not rng or len(rng) != 2:
                continue
            effect += self._overlap_fraction(left, (float(rng[0]), float(rng[1])))
        return effect


    def _simulate_action(self, snapshot: SituationalSnapshot, link: Any, action: dict[str, Any]) -> dict[str, Any]:
        adjusted_sinr = float(link.sinr_db)
        candidate_freq = link.center_freq_hz
        if action.get("frequency_shift_hz") and link.center_freq_hz:
            shift = _safe_float(action.get("frequency_shift_hz"), 0.0)
            candidate_freq = link.center_freq_hz + shift
            current_overlap = self._frequency_shift_effect(snapshot, link.link_id, link.center_freq_hz, link.bandwidth_hz)
            moved_overlap = self._frequency_shift_effect(snapshot, link.link_id, candidate_freq, link.bandwidth_hz)
            adjusted_sinr += max(-6.0, min(8.0, (current_overlap - moved_overlap) * 8.0))
        adjusted_sinr += _safe_float(action.get("tx_power_delta_db"), 0.0)
        jammer_delta = _safe_float(action.get("jammer_power_delta_db"), 0.0)
        if jammer_delta and (link.active_jammers or not action.get("jammer_id")):
            adjusted_sinr -= jammer_delta
        new_risk = _risk_from_sinr(adjusted_sinr)
        risk_reduction = _risk_score(link.risk_level.value) - _risk_score(new_risk)
        constraints_passed = bool(link.physical_consistency.get("passed", True)) and (candidate_freq is None or candidate_freq > 0)
        confidence = min(0.95, max(0.25, float(link.confidence) * 0.65 + (0.18 if constraints_passed else -0.15) + max(risk_reduction, 0) * 0.04))
        return {
            "action_id": action.get("action_id") or f"{link.link_id}:{action.get('type', 'candidate')}",
            "type": action.get("type", "candidate"),
            "link_id": link.link_id,
            "baseline_risk_level": link.risk_level.value,
            "baseline_risk_label": _risk_label(link.risk_level.value),
            "expected_risk_level": new_risk,
            "expected_risk_label": _risk_label(new_risk),
            "baseline_sinr_db": round(link.sinr_db, 2),
            "expected_sinr_db": round(adjusted_sinr, 2),
            "expected_sinr_delta_db": round(adjusted_sinr - link.sinr_db, 2),
            "risk_reduction": risk_reduction,
            "candidate_freq_hz": candidate_freq,
            "frequency_shift_hz": action.get("frequency_shift_hz"),
            "tx_power_delta_db": action.get("tx_power_delta_db"),
            "jammer_power_delta_db": action.get("jammer_power_delta_db"),
            "constraint_check": {"passed": constraints_passed, "rules": ["链路可见性", "频谱重叠", "SINR阈值", "物理一致性"]},
            "confidence": round(confidence, 2),
            "evidence_chain": [self._link_evidence(link), {"type": "action_hypothesis", **action}],
            "no_direct_control": True,
        }

    def _candidate_actions(self, snapshot: SituationalSnapshot, payload: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        payload = payload or {}
        selected = self._select_link(snapshot, payload)
        links = [selected] if selected else []
        extra = [link for link in self._visible_links(snapshot) if link not in links and link.risk_level.value in {"moderate", "severe", "unavailable"}]
        links.extend(sorted(extra, key=lambda item: item.sinr_db)[:6])
        actions = []
        for link in links[:8]:
            candidates = []
            for shift in (-500e6, -200e6, 200e6, 500e6):
                candidates.append({"type": "frequency_shift", "frequency_shift_hz": shift, "action_id": f"{link.link_id}:shift:{int(shift)}"})
            candidates.append({"type": "tx_power_adjust", "tx_power_delta_db": 3.0, "action_id": f"{link.link_id}:tx:+3"})
            candidates.append({"type": "jammer_mitigation", "jammer_power_delta_db": -6.0, "action_id": f"{link.link_id}:jammer:-6"})
            for item in candidates:
                actions.append(self._simulate_action(snapshot, link, item))
        if payload.get("frequency_shift_hz") or payload.get("tx_power_delta_db") or payload.get("jammer_power_delta_db"):
            link = selected or (links[0] if links else None)
            if link:
                actions.insert(0, self._simulate_action(snapshot, link, {
                    "type": "user_hypothesis",
                    "frequency_shift_hz": payload.get("frequency_shift_hz") or payload.get("freq_shift_hz"),
                    "tx_power_delta_db": payload.get("tx_power_delta_db"),
                    "jammer_power_delta_db": payload.get("jammer_power_delta_db"),
                    "jammer_id": payload.get("jammer_id"),
                    "action_id": f"{link.link_id}:user_hypothesis",
                }))
        actions.sort(key=lambda item: (item["constraint_check"]["passed"], item["risk_reduction"], item["expected_sinr_delta_db"], item["confidence"]), reverse=True)
        return actions[:24]

    @staticmethod
    def _pareto_front(actions: list[dict[str, Any]], limit: int = 8) -> list[dict[str, Any]]:
        front = []
        for action in actions:
            dominated = False
            for other in actions:
                if other is action:
                    continue
                if (other.get("risk_reduction", 0) >= action.get("risk_reduction", 0)
                    and other.get("confidence", 0) >= action.get("confidence", 0)
                    and abs(float(other.get("frequency_shift_hz") or 0)) <= abs(float(action.get("frequency_shift_hz") or 0))
                    and (other.get("risk_reduction", 0) > action.get("risk_reduction", 0) or other.get("confidence", 0) > action.get("confidence", 0))):
                    dominated = True
                    break
            if not dominated:
                front.append(action)
        return front[:limit]

    def what_if(self, snapshot: SituationalSnapshot, forecast: dict[str, Any], payload: dict[str, Any] | None = None) -> dict[str, Any]:
        payload = payload or {}
        impacts = self._counterfactual_links(snapshot, payload)
        worsened = [item for item in impacts if item["risk_delta"] > 0]
        improved = [item for item in impacts if item["risk_delta"] < 0 or item["delta_sinr_db"] > 0.5]
        candidate_actions = self._candidate_actions(snapshot, payload)
        pareto_front = self._pareto_front(candidate_actions)
        answer = (
            f"本次反事实推演在不修改当前运行场景的前提下，评估了 {len(impacts)} 条受影响链路，"
            f"并搜索了 {len(candidate_actions)} 个候选动作。"
            f"在该假设下，{len(worsened)} 条链路风险上升，{len(improved)} 条链路有所改善。"
        )
        return {
            "status": "ok",
            "simulation_mode": "non_mutating_counterfactual",
            "timestamp": snapshot.timestamp.isoformat(),
            "scenario_id": snapshot.scenario_id,
            "hypothesis": {
                "link_id": payload.get("link_id"),
                "jammer_id": payload.get("jammer_id"),
                "jammer_power_delta_db": _safe_float(payload.get("jammer_power_delta_db"), 0.0),
                "frequency_shift_hz": _safe_float(payload.get("frequency_shift_hz"), _safe_float(payload.get("freq_shift_hz"), 0.0)),
            },
            "baseline": {
                "visible_links": snapshot.kpi.get("visible_links", 0),
                "severe_risk_links": snapshot.kpi.get("severe_risk_links", 0),
                "spectrum_conflicts": snapshot.kpi.get("spectrum_conflicts", 0),
                "prediction_confidence": forecast.get("prediction_confidence", {}),
            },
            "counterfactual": {
                "affected_links": impacts[:30],
                "worsened_count": len(worsened),
                "improved_count": len(improved),
                "max_risk_delta": max([item["risk_delta"] for item in impacts] or [0]),
            },
            "candidate_actions": candidate_actions,
            "pareto_front": pareto_front,
            "answer": answer,
            "recommendations": self._recommend_from_impacts(impacts) + [f"候选动作：{item['link_id']} 执行 {item['type']}，预计 SINR 变化 {item['expected_sinr_delta_db']} dB，风险下降 {item['risk_reduction']}。" for item in pareto_front[:3]],
            "guardrails": {"no_direct_control": True, "requires_external_confirmation": True},
        }

    def _recommend_from_impacts(self, impacts: list[dict[str, Any]]) -> list[str]:
        if not impacts:
            return ["当前假设下未发现受影响链路，建议继续监测现有频谱态势。"]
        worst = impacts[0]
        items = [f"建议优先复核链路 {worst['link_id']}：反事实风险变化量为 {worst['risk_delta']}，SINR 变化为 {worst['delta_sinr_db']} dB。"]
        improved = [item for item in impacts if item.get("candidate_freq_hz") and item["delta_sinr_db"] > 0]
        if improved:
            best = sorted(improved, key=lambda item: item["delta_sinr_db"], reverse=True)[0]
            items.append(f"候选频点 {best['candidate_freq_hz']:.0f} Hz 可提交给下游频谱管控模块，对链路 {best['link_id']} 做进一步校核。")
        return items

    def recommend(self, snapshot: SituationalSnapshot, forecast: dict[str, Any], payload: dict[str, Any] | None = None) -> dict[str, Any]:
        payload = payload or {}
        target_link = self._select_link(snapshot, payload)
        high_risk = sorted(
            [link for link in self._visible_links(snapshot) if link.risk_level.value in {"moderate", "severe", "unavailable"}],
            key=lambda link: link.sinr_db,
        )
        if target_link and target_link not in high_risk:
            high_risk.insert(0, target_link)
        candidates = []
        for link in high_risk[:8]:
            base_freq = link.center_freq_hz
            shifts = [-200e6, 200e6, -500e6, 500e6] if base_freq else []
            options = []
            for shift in shifts:
                overlap_now = self._frequency_shift_effect(snapshot, link.link_id, base_freq, link.bandwidth_hz)
                overlap_new = self._frequency_shift_effect(snapshot, link.link_id, base_freq + shift, link.bandwidth_hz)
                expected_delta = max(-4.0, min(8.0, (overlap_now - overlap_new) * 8.0))
                options.append({
                    "candidate_freq_hz": base_freq + shift,
                    "shift_hz": shift,
                    "expected_sinr_delta_db": round(expected_delta, 2),
                    "expected_risk_level": _risk_from_sinr(link.sinr_db + expected_delta),
                    "expected_risk_label": _risk_label(_risk_from_sinr(link.sinr_db + expected_delta)),
                })
            options.sort(key=lambda item: item["expected_sinr_delta_db"], reverse=True)
            forecast_hit = next((item for item in forecast.get("future_high_risk_links", []) if item.get("link_id") == link.link_id), {})
            candidates.append({
                "link_id": link.link_id,
                "current_risk_level": link.risk_level.value,
                "current_risk_label": _risk_label(link.risk_level.value),
                "current_sinr_db": round(link.sinr_db, 2),
                "center_freq_hz": base_freq,
                "candidate_options": options[:2],
                "prediction": forecast_hit,
                "evidence": self._link_evidence(link),
                "confidence": round(min(0.92, max(0.35, float(link.confidence) * 0.75 + 0.15)), 2),
            })
        candidate_actions = self._candidate_actions(snapshot, payload)
        pareto_front = self._pareto_front(candidate_actions)
        knowledge = self.retrieve("decision guardrail spectrum conflict feedback recommend candidate action", limit=6)
        return {
            "status": "ok",
            "timestamp": snapshot.timestamp.isoformat(),
            "scenario_id": snapshot.scenario_id,
            "target": payload,
            "recommendations": candidates,
            "candidate_actions": candidate_actions,
            "pareto_front": pareto_front,
            "knowledge": knowledge,
            "knowledge": knowledge,
            "graph_facts": self.snapshot_graph_facts(snapshot, limit=40),
            "guardrails": {
                "no_direct_control": True,
                "downstream_authority": "频谱管理/捷变传输控制模块",
                "required_confirmation": ["频率规划", "链路预算", "任务优先级"],
            },
        }


    def causal_report(self, snapshot: SituationalSnapshot, forecast: dict[str, Any], payload: dict[str, Any] | None = None) -> dict[str, Any]:
        payload = payload or {}
        gateway = LLMGateway()
        time_window_s = int(payload.get("time_window_s", 300))
        common_guardrails = {
            "deterministic_sources": ["CognitiveEngine", "RiskEngine", "PropagationEngine", "SpectrumResource"],
            "counterfactual_is_non_mutating": True,
            "statistical_causality_claimed": False,
        }

        def _status_result(status: str, answer: str, confidence: float, **extra: Any) -> dict[str, Any]:
            return {
                "status": status,
                "status_label": ATTRIBUTION_STATUS_LABELS.get(status, status),
                "answer": answer,
                "confidence": confidence,
                "method": "evidence_based_attribution",
                "maturity": "prototype",
                "timestamp": snapshot.timestamp.isoformat(),
                "scenario_id": snapshot.scenario_id,
                "knowledge": knowledge,
                **extra,
            }

        link = self._select_link(snapshot, payload)
        if not link:
            result = _status_result("empty", "当前没有可用于归因分析的链路。", 0.5,
                                    target={}, contributions=[], evidence_chain=[],
                                    counterfactual={"simulation_mode": "non_mutating_counterfactual", "experiments": []},
                                    candidate_actions=[], narrative_generated=False)
            return gateway.fallback_response(result["answer"], confidence=result["confidence"],
                                             guardrails=common_guardrails, feature_name="evidence_attribution",
                                             **{k: v for k, v in result.items() if k not in ("answer", "confidence")})

        explain = self.explain(snapshot, {"link_id": link.link_id})
        active_jammers = link.active_jammers or []
        risk_reasons = next((item for item in snapshot.spectrum_resources.get("risk_explanations", []) if item.get("link_id") == link.link_id), {})
        conflicts = risk_reasons.get("conflicts", []) or []
        # Retrieve relevant knowledge rules for this link
        rag_query = f"{link.link_id} {link.risk_level.value} sinr spectrum physics attribution counterfactual evidence"
        knowledge = self.retrieve(rag_query, limit=8)
        experiments: list[dict[str, Any]] = []

        # Always attempt counterfactual experiments, even for normal links with jammers
        for item in active_jammers[:5]:
            jammer_id = item.get("id")
            result = self._counterfactual_links(snapshot, {"link_id": link.link_id, "jammer_id": jammer_id, "jammer_power_delta_db": -6.0})
            outcome = next((candidate for candidate in result if candidate["link_id"] == link.link_id), None)
            if not outcome or outcome["delta_sinr_db"] <= 0:
                continue
            experiments.append({
                "factor": "active_jammer",
                "id": jammer_id,
                "label": f"活动干扰源 {jammer_id or '-'}",
                "intervention": {"jammer_id": jammer_id, "jammer_power_delta_db": -6.0},
                "baseline_sinr_db": round(link.sinr_db, 2),
                "counterfactual_sinr_db": outcome["counterfactual_sinr_db"],
                "delta_sinr_db": outcome["delta_sinr_db"],
                "evidence": item,
            })

        if conflicts:
            shift_candidates = []
            for shift in (-500e6, -200e6, 200e6, 500e6):
                result = self._counterfactual_links(snapshot, {"link_id": link.link_id, "frequency_shift_hz": shift})
                outcome = next((candidate for candidate in result if candidate["link_id"] == link.link_id), None)
                if outcome:
                    shift_candidates.append((shift, outcome))
            best = max(shift_candidates, key=lambda candidate: candidate[1]["delta_sinr_db"], default=None)
            if best and best[1]["delta_sinr_db"] > 0:
                shift, outcome = best
                experiments.append({
                    "factor": "spectrum_conflict",
                    "id": f"{link.link_id}:spectrum_conflicts",
                    "label": "频谱重叠冲突",
                    "intervention": {"frequency_shift_hz": shift},
                    "baseline_sinr_db": round(link.sinr_db, 2),
                    "counterfactual_sinr_db": outcome["counterfactual_sinr_db"],
                    "delta_sinr_db": outcome["delta_sinr_db"],
                    "evidence": {"conflict_ids": [item.get("id") for item in conflicts[:5]], "conflicts": conflicts[:5]},
                })

        propagation = link.propagation_loss or {}
        propagation_components = {
            key: _safe_float(value, 0.0)
            for key, value in propagation.items()
            if key.endswith("_loss_db") or key.endswith("_margin_db")
        }
        propagation_components.pop("total_loss_db", None)
        propagation_components.pop("free_space_loss_db", None)
        dominant_loss = max(propagation_components.items(), key=lambda item: item[1], default=None)
        if dominant_loss and dominant_loss[1] > 0.01:
            delta = round(min(dominant_loss[1], 12.0), 3)
            experiments.append({
                "factor": "propagation_loss",
                "id": dominant_loss[0],
                "label": f"传播附加损耗 {dominant_loss[0]}",
                "intervention": {"set_component_loss_db": 0.0},
                "baseline_sinr_db": round(link.sinr_db, 2),
                "counterfactual_sinr_db": round(link.sinr_db + delta, 2),
                "delta_sinr_db": delta,
                "evidence": {"component": dominant_loss[0], "loss_db": dominant_loss[1], "propagation_loss": propagation},
            })

        budget = link.link_budget or {}
        if link.sinr_db < 15:
            action = self._simulate_action(snapshot, link, {"type": "link_margin_probe", "tx_power_delta_db": 3.0})
            experiments.append({
                "factor": "link_budget_margin",
                "id": link.link_id,
                "label": "链路预算裕度不足",
                "intervention": {"tx_power_delta_db": 3.0},
                "baseline_sinr_db": action["baseline_sinr_db"],
                "counterfactual_sinr_db": action["expected_sinr_db"],
                "delta_sinr_db": max(0.0, action["expected_sinr_delta_db"]),
                "evidence": {"sinr_db": link.sinr_db, "target_normal_sinr_db": 15.0, "link_budget": budget},
            })

        experiments = [item for item in experiments if item["delta_sinr_db"] > 0]
        total_delta = sum(item["delta_sinr_db"] for item in experiments)
        contributions = []
        for item in experiments:
            contributions.append({**item, "contribution": round(item["delta_sinr_db"] / total_delta, 6)})
        contributions.sort(key=lambda item: item["contribution"], reverse=True)
        if contributions:
            contributions[0]["contribution"] = round(contributions[0]["contribution"] + (1.0 - sum(item["contribution"] for item in contributions)), 6)

        if not contributions:
            # Always include RAG knowledge even in inconclusive state
            if active_jammers:
                unavailable_answer = (
                    f"链路 {link.link_id}（风险等级：{_risk_label(link.risk_level.value)}，SINR={link.sinr_db:.2f} dB）"
                    f"有 {len(active_jammers)} 个活跃干扰源，但固定反事实扰动未得到稳定的正向 SINR 差值。"
                    f"可能原因：干扰源功率不足以通过 -6 dB 干预产生显著改善，或链路 SINR 已接近理论下限。"
                    f"建议通过 /cognitive/what-if 尝试自定义推演假设。"
                )
            else:
                unavailable_answer = (
                    f"链路 {link.link_id}（风险等级：{_risk_label(link.risk_level.value)}，SINR={link.sinr_db:.2f} dB）"
                    f"无活跃干扰源且未发现频谱冲突或传播异常，反事实实验未产生有效贡献项。"
                )
            result = _status_result("inconclusive", unavailable_answer, 0.35,
                                    target={"link_id": link.link_id, "risk_level": link.risk_level.value, "risk_level_label": _risk_label(link.risk_level.value), "sinr_db": round(link.sinr_db, 2)},
                                    contributions=[], evidence_chain=explain.get("evidence_chain", []),
                                    counterfactual={"simulation_mode": "non_mutating_counterfactual", "experiments": experiments},
                                    candidate_actions=[], narrative_generated=False, knowledge=knowledge)
            return gateway.fallback_response(result["answer"],
                                             evidence=explain.get("evidence_chain", []),
                                             confidence=result["confidence"],
                                             guardrails=common_guardrails,
                                             feature_name="evidence_attribution",
                                             **{k: v for k, v in result.items() if k not in ("answer", "confidence")})

        top = contributions[0]
        answer = (
            f"链路 {link.link_id} 的首要证据归因是{top['label']}。固定反事实扰动使 SINR 改善 "
            f"{top['delta_sinr_db']:.2f} dB；该结果是可复现的原型归因，不代表统计因果证明。"
        )
        what_if = self.what_if(snapshot, forecast, {"link_id": link.link_id, "frequency_shift_hz": payload.get("frequency_shift_hz", 200e6)})
        llm_args = {
            "evidence": explain.get("evidence_chain", []),
            "recommendations": what_if.get("recommendations", []),
            "guardrails": common_guardrails,
            "feature_name": "evidence_attribution",
        }
        include_narrative = bool(payload.get("include_llm_narrative", True))
        if include_narrative:
            llm = gateway.chat(
                [
                    {"role": "system", "content": "你是电磁态势证据归因报告助手。只能复述给定的确定性证据和反事实差值，必须说明这不是统计因果证明，不得编造实体。"},
                    {"role": "user", "content": json.dumps({"target": link.link_id, "contributions": contributions[:6], "evidence": explain.get("evidence_chain", [])[:4], "time_window_s": time_window_s}, ensure_ascii=False)},
                ],
                fallback_answer=answer,
                **llm_args,
            )
        else:
            llm = gateway.fallback_response(answer, **llm_args)
        return {
            **llm,
            "status": "ok",
            "status_label": ATTRIBUTION_STATUS_LABELS.get("ok", "已完成"),
            "method": "evidence_based_attribution",
            "maturity": "prototype",
            "timestamp": snapshot.timestamp.isoformat(),
            "scenario_id": snapshot.scenario_id,
            "target": {"link_id": link.link_id, "risk_level": link.risk_level.value, "risk_level_label": _risk_label(link.risk_level.value), "sinr_db": round(link.sinr_db, 2)},
            "answer": llm.get("answer") or answer,
            "contributions": contributions,
            "evidence_chain": explain.get("evidence_chain", []),
            "knowledge": knowledge,
            "counterfactual": {"simulation_mode": "non_mutating_counterfactual", "baseline_sinr_db": round(link.sinr_db, 2), "experiments": experiments, "time_window_s": time_window_s},
            "candidate_actions": what_if.get("candidate_actions", [])[:8],
            "narrative_generated": include_narrative and not llm.get("fallback_used", True),
        }
