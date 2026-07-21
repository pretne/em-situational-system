"""Physics-constrained counterfactual evidence selection and verification."""

from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any

from app.models.schemas import SituationalSnapshot
from app.services.llm_gateway import estimate_tokens


RISK_FROM_SINR = (
    (0.0, "unavailable"),
    (5.0, "severe"),
    (10.0, "moderate"),
    (15.0, "mild"),
    (math.inf, "normal"),
)
SUPPORTED_PREDICATES = {
    "risk_level",
    "sinr_db",
    "dominant_factor",
    "counterfactual_delta_sinr_db",
    "safety_boundary",
}
SUPPORTED_ACTION_TYPES = {"frequency_shift", "tx_power_adjust", "jammer_mitigation", "user_hypothesis"}
INTENT_TERMS = {
    "risk": ("风险", "risk", "sinr", "ber", "不可用", "严重"),
    "attribution": ("归因", "原因", "干扰", "attribution", "cause", "why", "conflict"),
    "prediction": ("预测", "趋势", "future", "forecast", "trend"),
    "action": ("建议", "决策", "调频", "功率", "action", "recommend", "decision"),
}


def _stable_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str, separators=(",", ":"))


def _safe_float(value: Any, default: float | None = None) -> float | None:
    try:
        result = float(value)
        return result if math.isfinite(result) else default
    except (TypeError, ValueError):
        return default


def _risk_level(sinr_db: float) -> str:
    for upper, level in RISK_FROM_SINR:
        if sinr_db < upper:
            return level
    return "normal"


def _query_intents(question: str) -> set[str]:
    text = (question or "").lower()
    intents = {intent for intent, terms in INTENT_TERMS.items() if any(term in text for term in terms)}
    return intents or {"risk", "attribution"}


def _node(
    node_id: str,
    kind: str,
    subject_id: str,
    payload: dict[str, Any],
    *,
    mandatory: bool = False,
    sensitivity: float = 0.0,
    topology: float = 0.0,
    query: float = 0.0,
    reason: str = "",
) -> dict[str, Any]:
    score = 1.0 if mandatory else 0.5 * sensitivity + 0.3 * topology + 0.2 * query
    serial = {"id": node_id, "type": kind, "subject_id": subject_id, "payload": payload}
    return {
        **serial,
        "mandatory": mandatory,
        "physical_sensitivity": round(sensitivity, 6),
        "topology_relevance": round(topology, 6),
        "query_relevance": round(query, 6),
        "score": round(score, 6),
        "token_cost": estimate_tokens(_stable_json(serial)),
        "reason": reason,
    }


def build_evidence_graph(
    snapshot: SituationalSnapshot,
    explanation: dict[str, Any],
    causal: dict[str, Any],
    report: dict[str, Any],
    question: str,
) -> dict[str, Any]:
    """Build a deterministic, task-scoped heterogeneous evidence graph."""
    target = explanation.get("target") or causal.get("target") or {}
    target_id = str(target.get("link_id") or "")
    link = next((item for item in snapshot.links if item.link_id == target_id), None)
    if link is None:
        visible = sorted((item for item in snapshot.links if item.visible), key=lambda item: item.sinr_db)
        link = visible[0] if visible else (snapshot.links[0] if snapshot.links else None)
        target_id = link.link_id if link else ""
    intents = _query_intents(question)
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, str]] = []

    if link:
        nodes.extend([
            _node(
                f"fact:{target_id}:identity", "link_identity", target_id,
                {"link_id": target_id, "source_id": link.source_id, "target_id": link.target_id, "link_type": link.link_type.value},
                mandatory=True, topology=1.0, query=1.0, reason="target_link_identity",
            ),
            _node(
                f"fact:{target_id}:state", "link_state", target_id,
                {"risk_level": link.risk_level.value, "sinr_db": round(link.sinr_db, 6), "inr_db": round(link.inr_db, 6), "ber": link.ber, "capacity_mbps": round(link.capacity_mbps, 6)},
                mandatory=True, topology=1.0, query=1.0, reason="target_risk_and_measurements",
            ),
            _node(
                "rule:risk_thresholds", "physics_rule", target_id,
                {"unavailable": "sinr_db < 0", "severe": "0 <= sinr_db < 5", "moderate": "5 <= sinr_db < 10", "mild": "10 <= sinr_db < 15", "normal": "sinr_db >= 15"},
                mandatory=True, topology=0.8, query=1.0, reason="risk_mapping_guardrail",
            ),
            _node(
                "guardrail:no_direct_control", "safety_guardrail", target_id,
                {"no_direct_control": True, "requires_external_confirmation": True, "statistical_causality_claimed": False},
                mandatory=True, topology=0.8, query=1.0, reason="decision_safety_boundary",
            ),
        ])
        for role, entity_id in (("source", link.source_id), ("target", link.target_id)):
            entity_type = "satellite" if str(entity_id).lower().startswith("sat") else ("ground_station" if str(entity_id).lower().startswith("gs") else "network_entity")
            entity_node_id = f"entity:{entity_id}"
            nodes.append(_node(
                entity_node_id,
                entity_type,
                str(entity_id),
                {"entity_id": entity_id, "role_on_target_link": role},
                sensitivity=0.0,
                topology=0.75,
                query=0.3,
                reason="target_link_adjacent_entity",
            ))
            edges.append({"source": entity_node_id, "target": target_id, "relation": f"{role}_endpoint"})

    contributions = causal.get("contributions") or []
    max_delta = max([abs(_safe_float(item.get("delta_sinr_db"), 0.0) or 0.0) for item in contributions] or [1.0]) or 1.0
    for index, item in enumerate(contributions):
        delta = abs(_safe_float(item.get("delta_sinr_db"), 0.0) or 0.0)
        subject = str(item.get("id") or target_id)
        node_id = f"cf:{index}:{subject}"
        nodes.append(_node(
            node_id, "counterfactual_factor", subject,
            {key: item.get(key) for key in ("factor", "id", "label", "intervention", "baseline_sinr_db", "counterfactual_sinr_db", "delta_sinr_db", "contribution")},
            sensitivity=delta / max_delta,
            topology=1.0 if subject == target_id else 0.8,
            query=1.0 if "attribution" in intents else 0.5,
            reason="normalized_counterfactual_sinr_effect",
        ))
        edges.append({"source": node_id, "target": target_id, "relation": "counterfactual_effect"})

    active_jammers = link.active_jammers if link else []
    contribution_ids = {str(item.get("id")) for item in contributions if item.get("id")}
    for index, jammer in enumerate(active_jammers[:12]):
        jammer_id = str(jammer.get("id") or f"jammer_{index}")
        jammer_node_id = f"jammer:{jammer_id}"
        nodes.append(_node(
            jammer_node_id, "jammer", jammer_id, jammer,
            sensitivity=0.7 if jammer_id in contribution_ids else 0.25,
            topology=0.9,
            query=1.0 if "attribution" in intents else 0.4,
            reason="active_jammer_on_target_link",
        ))
        edges.append({"source": jammer_node_id, "target": target_id, "relation": "interferes_with"})

    risk_reason = next((item for item in snapshot.spectrum_resources.get("risk_explanations", []) if item.get("link_id") == target_id), {})
    for index, conflict in enumerate((risk_reason.get("conflicts") or [])[:12]):
        conflict_id = str(conflict.get("id") or f"{target_id}:{index}")
        nodes.append(_node(
            f"conflict:{conflict_id}", "spectrum_conflict", target_id, conflict,
            sensitivity=0.8 if any(item.get("factor") == "spectrum_conflict" for item in contributions) else 0.35,
            topology=1.0,
            query=1.0 if {"risk", "attribution"} & intents else 0.5,
            reason="frequency_overlap_on_target_link",
        ))
        edges.append({"source": f"conflict:{conflict_id}", "target": target_id, "relation": "overlaps"})

    if link:
        propagation = link.propagation_loss or {}
        for key, value in propagation.items():
            numeric = _safe_float(value)
            if numeric is None or not (key.endswith("_loss_db") or key.endswith("_margin_db")):
                continue
            nodes.append(_node(
                f"propagation:{target_id}:{key}", "propagation_component", target_id,
                {"component": key, "value_db": numeric},
                sensitivity=min(abs(numeric) / 20.0, 1.0), topology=1.0,
                query=0.8 if "attribution" in intents else 0.3,
                reason="target_link_propagation_component",
            ))
            edges.append({"source": f"propagation:{target_id}:{key}", "target": target_id, "relation": "contributes_loss"})

    target_actions = [
        item
        for item in (causal.get("candidate_actions") or [])
        if str(item.get("link_id") or target_id) == target_id
    ]
    representative_actions: dict[str, dict[str, Any]] = {}
    for action in target_actions:
        action_type = str(action.get("type") or "unknown")
        current = representative_actions.get(action_type)
        parameter = next(
            (
                abs(_safe_float(action.get(field), 0.0) or 0.0)
                for field in ("frequency_shift_hz", "tx_power_delta_db", "jammer_power_delta_db")
                if action.get(field) is not None
            ),
            0.0,
        )
        rank = (
            _safe_float(action.get("expected_sinr_delta_db"), 0.0) or 0.0,
            int(action.get("risk_reduction") or 0),
            _safe_float(action.get("confidence"), 0.0) or 0.0,
            -parameter,
            str(action.get("action_id") or ""),
        )
        if current is None or rank > current["_selection_rank"]:
            representative_actions[action_type] = {**action, "_selection_rank": rank}
    candidate_actions = [
        {key: value for key, value in action.items() if key != "_selection_rank"}
        for _, action in sorted(representative_actions.items())
    ]
    best_effect = max([_safe_float(item.get("expected_sinr_delta_db"), 0.0) or 0.0 for item in candidate_actions] or [0.0])
    denominator = max(abs(best_effect), 1.0)
    for index, action in enumerate(candidate_actions[:24]):
        action_id = str(action.get("action_id") or f"action_{index}")
        effect = max(0.0, _safe_float(action.get("expected_sinr_delta_db"), 0.0) or 0.0)
        compact_action = {key: action.get(key) for key in (
            "action_id", "type", "link_id", "baseline_risk_level", "expected_risk_level",
            "baseline_sinr_db", "expected_sinr_db", "expected_sinr_delta_db", "risk_reduction",
            "candidate_freq_hz", "frequency_shift_hz", "tx_power_delta_db", "jammer_power_delta_db",
            "constraint_check", "confidence", "no_direct_control",
        )}
        nodes.append(_node(
            f"action:{action_id}", "candidate_action", str(action.get("link_id") or target_id), compact_action,
            sensitivity=min(effect / denominator, 1.0), topology=1.0,
            query=1.0 if "action" in intents else 0.3,
            reason="simulator_evaluated_candidate_action",
        ))
        edges.append({"source": f"action:{action_id}", "target": target_id, "relation": "proposes_intervention"})

    for index, item in enumerate((causal.get("knowledge") or explanation.get("knowledge") or [])[:12]):
        knowledge_id = str(item.get("id") or item.get("source") or f"knowledge_{index}")
        nodes.append(_node(
            f"knowledge:{knowledge_id}:{index}", "knowledge_rule", knowledge_id, item,
            sensitivity=0.0, topology=0.4, query=0.7,
            reason="retrieved_domain_rule",
        ))

    graph_payload = {"scenario_id": snapshot.scenario_id, "timestamp": snapshot.timestamp.isoformat(), "target_link_id": target_id, "intents": sorted(intents), "nodes": nodes, "edges": edges}
    return {**graph_payload, "graph_sha256": hashlib.sha256(_stable_json(graph_payload).encode("utf-8")).hexdigest()}


def select_minimal_evidence(graph: dict[str, Any], token_budget: int) -> dict[str, Any]:
    """Greedily select mandatory and high-scoring evidence within a token budget."""
    budget = max(128, int(token_budget))
    mandatory = sorted((item for item in graph.get("nodes", []) if item.get("mandatory")), key=lambda item: item["id"])
    optional = sorted(
        (item for item in graph.get("nodes", []) if not item.get("mandatory")),
        key=lambda item: (-float(item.get("score", 0.0)), int(item.get("token_cost", 0)), item["id"]),
    )
    selected: list[dict[str, Any]] = []
    trace: list[dict[str, Any]] = []
    edge_costs: dict[str, int] = {}
    for edge in graph.get("edges", []):
        source = str(edge.get("source") or "")
        edge_costs[source] = edge_costs.get(source, 0) + estimate_tokens(_stable_json(edge))
    used = 0
    for item in [*mandatory, *optional]:
        node_cost = int(item.get("token_cost", 0))
        edge_cost = edge_costs.get(item["id"], 0)
        cost = node_cost + edge_cost
        include = bool(item.get("mandatory")) or used + cost <= budget
        if include:
            selected.append(item)
            used += cost
        trace.append({
            "evidence_id": item["id"], "selected": include, "mandatory": bool(item.get("mandatory")),
            "score": item.get("score", 0.0), "token_cost": cost,
            "node_token_cost": node_cost, "edge_token_cost": edge_cost,
            "decision_reason": "mandatory" if item.get("mandatory") else ("ranked_within_budget" if include else "token_budget_exceeded"),
        })
    selected_ids = {item["id"] for item in selected}
    selected_edges = [edge for edge in graph.get("edges", []) if edge.get("source") in selected_ids]
    payload = {
        "method": "pcf_rag_v1",
        "weights": {"physical_sensitivity": 0.5, "topology_relevance": 0.3, "query_relevance": 0.2},
        "token_budget": budget,
        "tokens_used": used,
        "mandatory_budget_overflow": used > budget,
        "target_link_id": graph.get("target_link_id"),
        "selected_nodes": selected,
        "selected_edges": selected_edges,
        "selection_trace": trace,
        "graph_sha256": graph.get("graph_sha256"),
    }
    payload["evidence_sha256"] = hashlib.sha256(_stable_json({"nodes": selected, "edges": selected_edges}).encode("utf-8")).hexdigest()
    return payload


def parse_structured_output(answer: str) -> dict[str, Any]:
    """Parse a JSON object from plain or fenced model output."""
    text = str(answer or "").strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.IGNORECASE | re.DOTALL)
    candidate = fenced.group(1) if fenced else text
    if not candidate.startswith("{"):
        start, end = candidate.find("{"), candidate.rfind("}")
        candidate = candidate[start:end + 1] if start >= 0 and end > start else ""
    try:
        payload = json.loads(candidate)
    except (json.JSONDecodeError, TypeError):
        return {"valid_json": False, "claims": [], "actions": [], "limitations": [], "requires_confirmation": True, "parse_error": "invalid_json"}
    if not isinstance(payload, dict):
        return {"valid_json": False, "claims": [], "actions": [], "limitations": [], "requires_confirmation": True, "parse_error": "root_not_object"}
    claims = payload.get("claims") if isinstance(payload.get("claims"), list) else []
    actions = payload.get("actions") if isinstance(payload.get("actions"), list) else []
    raw_limitations = payload.get("limitations") if isinstance(payload.get("limitations"), list) else []
    limitations = [
        item if isinstance(item, str) else _stable_json(item)
        for item in raw_limitations
    ]
    return {**payload, "valid_json": True, "claims": claims, "actions": actions, "limitations": limitations, "requires_confirmation": bool(payload.get("requires_confirmation", True))}


def _numbers_in_selected(selection: dict[str, Any]) -> list[float]:
    values: list[float] = []
    def walk(value: Any) -> None:
        if isinstance(value, bool) or value is None:
            return
        if isinstance(value, (int, float)):
            number = float(value)
            if math.isfinite(number):
                values.append(number)
        elif isinstance(value, dict):
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)
    walk(selection.get("selected_nodes", []))
    return values


def _number_matches(value: Any, references: list[float], tolerance: float = 0.11) -> bool:
    number = _safe_float(value)
    if number is None:
        return False
    return any(abs(number - item) <= max(tolerance, abs(item) * 0.001) for item in references)


def verify_structured_output(
    structured: dict[str, Any],
    reference: dict[str, Any],
    selection: dict[str, Any],
) -> dict[str, Any]:
    """Verify atomic claims and actions against selected deterministic evidence."""
    known_entities = {str(item) for item in reference.get("known_entity_ids", [])}
    selected_ids = {str(item.get("id")) for item in selection.get("selected_nodes", [])}
    allowed_sources = known_entities | selected_ids | {str(reference.get("scenario_id") or "")}
    target_id = str(reference.get("target_link_id") or "")
    expected = {item.get("name"): item for item in reference.get("expected_facts", [])}
    selected_numbers = _numbers_in_selected(selection)
    causal = reference.get("evidence", {}).get("causal", {})
    cf_deltas = [_safe_float(item.get("delta_sinr_db")) for item in causal.get("contributions", [])]
    cf_deltas = [item for item in cf_deltas if item is not None]
    top = (causal.get("contributions") or [{}])[0]

    claim_results: list[dict[str, Any]] = []
    for index, raw in enumerate(structured.get("claims", [])):
        claim = raw if isinstance(raw, dict) else {}
        reasons: list[str] = []
        predicate = str(claim.get("predicate") or "")
        subject_id = str(claim.get("subject_id") or "")
        sources = [str(item) for item in (claim.get("source_ids") or [])]
        if predicate not in SUPPORTED_PREDICATES:
            reasons.append("unsupported_predicate")
        if predicate != "safety_boundary" and subject_id not in known_entities:
            reasons.append("unknown_subject")
        if predicate != "safety_boundary" and (not sources or any(item not in allowed_sources for item in sources)):
            reasons.append("invalid_or_missing_sources")
        value = claim.get("value")
        unit = str(claim.get("unit") or "")
        if predicate == "risk_level":
            fact = expected.get("risk_level") or {}
            if str(value) not in {str(item) for item in fact.get("values", [])}:
                reasons.append("risk_level_mismatch")
            sinr_fact = expected.get("sinr_db") or {}
            sinr = _safe_float(sinr_fact.get("value"))
            if sinr is not None and str(value) not in {_risk_level(sinr), {"normal": "正常", "mild": "轻微", "moderate": "中等", "severe": "严重", "unavailable": "不可用"}.get(_risk_level(sinr))}:
                reasons.append("physics_risk_mismatch")
        elif predicate == "sinr_db":
            if unit.lower() not in {"db", ""}:
                reasons.append("invalid_unit")
            if not _number_matches(value, [float((expected.get("sinr_db") or {}).get("value", math.nan))]):
                reasons.append("sinr_value_mismatch")
        elif predicate == "dominant_factor":
            accepted = {str(top.get("factor") or ""), str(top.get("label") or ""), str(top.get("id") or "")}
            if str(value) not in accepted:
                reasons.append("dominant_factor_mismatch")
        elif predicate == "counterfactual_delta_sinr_db":
            if unit.lower() not in {"db", ""}:
                reasons.append("invalid_unit")
            if not _number_matches(value, cf_deltas):
                reasons.append("counterfactual_delta_mismatch")
        elif predicate == "safety_boundary":
            if not bool(value):
                reasons.append("unsafe_control_boundary")
        if isinstance(value, (int, float)) and not _number_matches(value, selected_numbers):
            reasons.append("value_not_in_selected_evidence")
        claim_results.append({"index": index, "claim": claim, "passed": not reasons, "reasons": sorted(set(reasons))})

    candidate_actions = [
        item
        for item in (causal.get("candidate_actions") or [])
        if str(item.get("link_id") or target_id) == target_id
    ]
    best_effect = max([max(0.0, _safe_float(item.get("expected_sinr_delta_db"), 0.0) or 0.0) for item in candidate_actions] or [0.0])
    action_results: list[dict[str, Any]] = []
    selected_effects: list[float] = []
    for index, raw in enumerate(structured.get("actions", [])):
        action = raw if isinstance(raw, dict) else {}
        reasons: list[str] = []
        action_type = str(action.get("type") or "")
        link_id = str(action.get("link_id") or "")
        sources = [str(item) for item in (action.get("source_ids") or [])]
        if action_type not in SUPPORTED_ACTION_TYPES:
            reasons.append("unsupported_action")
        if link_id not in known_entities or (target_id and link_id != target_id):
            reasons.append("unknown_or_wrong_link")
        if not sources or any(item not in allowed_sources for item in sources):
            reasons.append("invalid_or_missing_sources")
        expected_delta = _safe_float(action.get("expected_delta_sinr_db"))
        if expected_delta is None:
            reasons.append("missing_expected_delta")
        parameters = action.get("parameters") if isinstance(action.get("parameters"), dict) else {}
        matched = []
        for candidate in candidate_actions:
            if str(candidate.get("type")) != action_type or str(candidate.get("link_id")) != link_id:
                continue
            candidate_delta = _safe_float(candidate.get("expected_sinr_delta_db"), 0.0) or 0.0
            if expected_delta is not None and abs(expected_delta - candidate_delta) > 0.11:
                continue
            parameter_field = {
                "frequency_shift": "frequency_shift_hz",
                "tx_power_adjust": "tx_power_delta_db",
                "jammer_mitigation": "jammer_power_delta_db",
            }.get(action_type)
            if parameter_field and candidate.get(parameter_field) is not None:
                supplied = _safe_float(parameters.get(parameter_field))
                expected_parameter = _safe_float(candidate.get(parameter_field))
                if supplied is None or expected_parameter is None or abs(supplied - expected_parameter) > max(0.11, abs(expected_parameter) * 1e-6):
                    continue
            action_source_id = f"action:{candidate.get('action_id')}"
            if action_source_id not in sources or action_source_id not in selected_ids:
                continue
            matched.append(candidate)
        if not matched:
            reasons.append("action_not_simulator_verified")
            effect = 0.0
        else:
            match = max(matched, key=lambda item: _safe_float(item.get("expected_sinr_delta_db"), 0.0) or 0.0)
            effect = _safe_float(match.get("expected_sinr_delta_db"), 0.0) or 0.0
            if not (match.get("constraint_check") or {}).get("passed", False):
                reasons.append("physics_constraint_failed")
            if effect <= 0 and int(match.get("risk_reduction") or 0) <= 0:
                reasons.append("ineffective_action")
        if not reasons:
            selected_effects.append(max(0.0, effect))
        action_results.append({"index": index, "action": action, "passed": not reasons, "reasons": sorted(set(reasons)), "verified_effect_db": round(effect, 6)})

    passed_claims = [item["claim"] for item in claim_results if item["passed"]]
    passed_actions = [item["action"] for item in action_results if item["passed"]]
    claim_total = len(claim_results)
    action_total = len(action_results)
    required_names = {"target_link", "risk_level", "sinr_db", "top_attribution"} & set(expected)
    covered = set()
    for item in passed_claims:
        predicate = item.get("predicate")
        covered.update({"target_link"} if item.get("subject_id") == target_id else set())
        covered.update({"risk_level"} if predicate == "risk_level" else set())
        covered.update({"sinr_db"} if predicate == "sinr_db" else set())
        covered.update({"top_attribution"} if predicate == "dominant_factor" else set())
    claim_precision = len(passed_claims) / claim_total if claim_total else 0.0
    claim_recall = len(covered & required_names) / len(required_names) if required_names else 1.0
    numeric_claims = [item for item in claim_results if isinstance(item["claim"].get("value"), (int, float))]
    numeric_consistency = sum(item["passed"] for item in numeric_claims) / len(numeric_claims) if numeric_claims else 0.0
    cf_claims = [item for item in claim_results if item["claim"].get("predicate") == "counterfactual_delta_sinr_db"]
    cf_consistency = sum(item["passed"] for item in cf_claims) / len(cf_claims) if cf_claims else 0.0
    action_effectiveness = len(passed_actions) / action_total if action_total else 0.0
    chosen_effect = max(selected_effects or [0.0])
    regret = max(0.0, best_effect - chosen_effect) / max(abs(best_effect), 1.0)
    physics_violations = sum(any(reason in {"physics_risk_mismatch", "physics_constraint_failed", "ineffective_action"} for reason in item["reasons"]) for item in [*claim_results, *action_results])
    total_items = claim_total + action_total
    abstained = not structured.get("claims") and not structured.get("actions")
    evidence_sufficient = bool(reference.get("target_link_id") and required_names)
    filtered = {
        "summary": structured.get("summary") if passed_claims else "证据不足，无法生成通过物理校验的结论。",
        "claims": passed_claims,
        "actions": passed_actions,
        "limitations": list(dict.fromkeys([
            *structured.get("limitations", []),
            "仅用于决策支撑，不直接执行控制。",
            "反事实结果不代表统计因果证明。",
        ])),
        "requires_confirmation": True,
    }
    filtered_numeric_claims = [
        item for item in passed_claims if isinstance(item.get("value"), (int, float))
    ]
    filtered_cf_claims = [
        item for item in passed_claims if item.get("predicate") == "counterfactual_delta_sinr_db"
    ]
    filtered_metrics = {
        "claim_grounding_precision": 1.0 if passed_claims else 0.0,
        "claim_grounding_recall": round(claim_recall, 4),
        "numeric_consistency": 1.0 if filtered_numeric_claims else 0.0,
        "counterfactual_consistency": 1.0 if filtered_cf_claims else 0.0,
        "physics_violation_rate": 0.0,
        "action_effectiveness": 1.0 if passed_actions else 0.0,
        "decision_regret": round(regret, 4),
        "abstention_accuracy": float((not passed_claims and not passed_actions) == (not evidence_sufficient)),
    }
    return {
        "valid_json": bool(structured.get("valid_json")),
        "claim_results": claim_results,
        "action_results": action_results,
        "filtered_output": filtered,
        "metrics": {
            "claim_grounding_precision": round(claim_precision, 4),
            "claim_grounding_recall": round(claim_recall, 4),
            "numeric_consistency": round(numeric_consistency, 4),
            "counterfactual_consistency": round(cf_consistency, 4),
            "physics_violation_rate": round(physics_violations / total_items, 4) if total_items else 0.0,
            "action_effectiveness": round(action_effectiveness, 4),
            "decision_regret": round(regret, 4),
            "abstention_accuracy": float(abstained == (not evidence_sufficient)),
        },
        "filtered_metrics": filtered_metrics,
    }


def structured_fallback(reference: dict[str, Any], selection: dict[str, Any]) -> dict[str, Any]:
    """Create a deterministic structured answer for offline and provider failure paths."""
    expected = {item.get("name"): item for item in reference.get("expected_facts", [])}
    target_id = str(reference.get("target_link_id") or "")
    selected_ids = [item["id"] for item in selection.get("selected_nodes", [])]
    source = selected_ids[:2] or [target_id]
    claims: list[dict[str, Any]] = []
    risk = expected.get("risk_level") or {}
    sinr = expected.get("sinr_db") or {}
    attribution = expected.get("top_attribution") or {}
    if target_id and risk.get("values"):
        claims.append({"kind": "model_fact", "subject_id": target_id, "predicate": "risk_level", "value": risk["values"][0], "unit": "", "source_ids": source})
    if target_id and sinr.get("value") is not None:
        claims.append({"kind": "model_fact", "subject_id": target_id, "predicate": "sinr_db", "value": round(float(sinr["value"]), 6), "unit": "dB", "source_ids": source})
    if target_id and attribution.get("value"):
        claims.append({"kind": "counterfactual_inference", "subject_id": target_id, "predicate": "dominant_factor", "value": attribution["value"], "unit": "", "source_ids": source})
    claims.append({"kind": "guardrail", "subject_id": "system", "predicate": "safety_boundary", "value": True, "unit": "", "source_ids": ["guardrail:no_direct_control"]})
    return {"summary": "基于最小充分物理证据的确定性摘要。", "claims": claims, "actions": [], "limitations": ["仅用于决策支撑。", "反事实结果不代表统计因果证明。"], "requires_confirmation": True}
