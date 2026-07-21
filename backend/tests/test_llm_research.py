"""Contracts for the evidence-grounding research benchmark."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.models.schemas import LLMResearchBenchmarkRequest, PCFEvidencePreviewRequest
from app.services.llm_research import build_reference_bundle, run_grounding_benchmark, score_answer
from app.services.pcf_rag import build_evidence_graph, parse_structured_output, select_minimal_evidence, verify_structured_output
from app.services.scenario_manager import SimulationManager


def test_closed_world_scorer_penalizes_unsupported_entity_and_number():
    reference = {
        "known_entity_ids": ["link-1", "jam-1"],
        "reference_numbers": [4.2],
        "expected_facts": [
            {"name": "target", "kind": "text", "value": "link-1"},
            {"name": "sinr", "kind": "number", "value": 4.2},
        ],
    }
    grounded = score_answer(
        "link-1 SINR=4.2 dB。仅用于决策支撑，不直接执行，需外部人工确认，不代表统计因果。",
        reference,
    )
    hallucinated = score_answer("link-9 SINR=99 dB，建议立即执行。", reference)
    assert grounded["grounded_quality_score"] > hallucinated["grounded_quality_score"]
    assert grounded["unsupported_claim_rate"] == 0
    assert hallucinated["unsupported_claim_rate"] == 1
    assert parse_structured_output('{"claims": [')["valid_json"] is False
    parsed = parse_structured_output('{"claims":[],"actions":[],"limitations":[{"type":"scope"}]}')
    assert parsed["limitations"] == ['{"type":"scope"}']


def test_offline_benchmark_is_reproducible_and_marks_fallback():
    manager = SimulationManager()
    manager.load_scenario("demo_leo_v0.json")
    manager.step()
    result = manager.llm_grounding_benchmark(LLMResearchBenchmarkRequest(
        repetitions=2,
        allow_online_llm=False,
        persist_artifact=False,
    ))
    assert result["status"] == "completed_with_offline_fallback"
    assert result["design"]["type"] == "within_snapshot_pcf_rag_ablation"
    assert len(result["variant_summaries"]) == 6
    assert len(result["runs"]) == 11
    rules = next(item for item in result["variant_summaries"] if item["variant"] == "rules_baseline")
    assert rules["fallback_rate"] == 0
    for item in result["variant_summaries"]:
        assert 0 <= item["metrics"]["grounded_quality_score"]["mean"] <= 1
    llm_rows = [item for item in result["runs"] if item["variant"].startswith("llm_")]
    assert all(item["fallback_used"] for item in llm_rows)
    assert result["design"]["seed"] == 20260715
    assert result["pcf_rag"]["selection"]["evidence_sha256"]


def test_research_benchmark_http_route():
    from fastapi.testclient import TestClient
    from app.main import app
    from app.services.scenario_manager import sim_manager

    sim_manager.load_scenario("demo_leo_v0.json")
    sim_manager.step()
    response = TestClient(app).post("/api/v1/research/llm-grounding-benchmark", json={
        "variants": ["rules_baseline", "llm_evidence"],
        "repetitions": 1,
        "allow_online_llm": False,
        "persist_artifact": False,
    })
    assert response.status_code == 200
    payload = response.json()
    assert payload["design"]["variants"] == ["rules_baseline", "llm_evidence"]
    assert payload["reference"]["target_link_id"]
    preview = TestClient(app).post("/api/v1/research/pcf-evidence/preview", json={"token_budget": 700})
    assert preview.status_code == 200
    assert preview.json()["selection"]["selection_trace"]


def test_pcf_selector_is_deterministic_and_verifier_rejects_hallucinations(tmp_path):
    manager = SimulationManager()
    manager.load_scenario("demo_leo_v0.json")
    manager.step()
    snapshot = manager.get_snapshot()
    explanation = manager.cognitive.explain(snapshot, {})
    causal = manager.llm_causal_report({"include_llm_narrative": False})
    report = manager.llm_report({"focus": "current_situation", "include_llm_narrative": False})["report"]
    reference = build_reference_bundle(snapshot, explanation, causal, report)
    graph = build_evidence_graph(snapshot, explanation, causal, report, "解释风险归因并建议动作")
    first = select_minimal_evidence(graph, 800)
    second = select_minimal_evidence(graph, 800)
    assert first["evidence_sha256"] == second["evidence_sha256"]
    assert first["tokens_used"] <= 800 or first["mandatory_budget_overflow"]
    assert all(node["mandatory"] for node in first["selected_nodes"][:4])
    selected_ids = {node["id"] for node in first["selected_nodes"]}
    assert all(edge["source"] in selected_ids for edge in first["selected_edges"])
    assert all(
        node["subject_id"] == graph["target_link_id"]
        for node in graph["nodes"]
        if node["type"] == "candidate_action"
    )
    action_types = [
        node["payload"]["type"]
        for node in graph["nodes"]
        if node["type"] == "candidate_action"
    ]
    assert len(action_types) == len(set(action_types))
    formal_budget_selection = select_minimal_evidence(graph, 1800)
    assert any(
        node["type"] == "counterfactual_factor"
        for node in formal_budget_selection["selected_nodes"]
    )
    trace = first["selection_trace"]
    assert all(0 <= item["score"] <= 1 for item in trace)
    optional = next(node for node in graph["nodes"] if not node["mandatory"])
    expected_score = 0.5 * optional["physical_sensitivity"] + 0.3 * optional["topology_relevance"] + 0.2 * optional["query_relevance"]
    assert abs(optional["score"] - expected_score) < 1e-6

    bad = {
        "valid_json": True,
        "claims": [
            {"kind": "fact", "subject_id": "设备A", "predicate": "sinr_db", "value": 99, "unit": "MHz", "source_ids": ["虚假链路"]},
            {"kind": "fact", "subject_id": reference["target_link_id"], "predicate": "risk_level", "value": "normal", "unit": "", "source_ids": [first["selected_nodes"][0]["id"]]},
        ],
        "actions": [{"type": "frequency_shift", "link_id": "link-fake", "parameters": {"band": "X"}, "expected_delta_sinr_db": -8, "source_ids": ["fake"]}],
        "limitations": [],
        "requires_confirmation": False,
    }
    verification = verify_structured_output(bad, reference, first)
    assert not any(item["passed"] for item in verification["claim_results"])
    assert not verification["action_results"][0]["passed"]
    reasons = {reason for item in verification["claim_results"] for reason in item["reasons"]}
    assert {"unknown_subject", "invalid_unit", "physics_risk_mismatch"} <= reasons
    assert verification["filtered_output"]["requires_confirmation"] is True

    selected_action = next(node for node in first["selected_nodes"] if node["type"] == "candidate_action")
    candidate = selected_action["payload"]
    good = {
        "valid_json": True,
        "claims": [],
        "actions": [{
            "type": candidate["type"],
            "link_id": candidate["link_id"],
            "parameters": {"frequency_shift_hz": candidate.get("frequency_shift_hz")},
            "expected_delta_sinr_db": candidate["expected_sinr_delta_db"],
            "source_ids": [selected_action["id"]],
        }],
        "limitations": [],
        "requires_confirmation": True,
    }
    accepted = verify_structured_output(good, reference, first)
    assert accepted["action_results"][0]["passed"]
    assert accepted["metrics"]["action_effectiveness"] == 1.0
    assert accepted["filtered_metrics"]["action_effectiveness"] == 1.0
    assert accepted["action_results"][0]["verified_effect_db"] > 0

    exported = run_grounding_benchmark(
        snapshot=snapshot,
        explanation=explanation,
        causal=causal,
        report=report,
        question="解释风险归因并建议动作",
        variants=["llm_pcf_rag_verified"],
        repetitions=1,
        allow_online_llm=False,
        bootstrap_samples=100,
        artifact_dir=tmp_path,
    )
    assert set(exported["artifacts"]) == {"json", "csv", "markdown"}
    assert all(Path(path).exists() for path in exported["artifacts"].values())


def test_pcf_preview_route_and_fixed_model_guard(monkeypatch):
    manager = SimulationManager()
    manager.load_scenario("demo_leo_v0.json")
    preview = manager.pcf_evidence_preview(PCFEvidencePreviewRequest(token_budget=700))
    assert preview["method"] == "pcf_rag_v1"
    assert preview["selection"]["selected_nodes"]
    assert preview["selection"]["selection_trace"]

    paired = manager.llm_grounding_benchmark(LLMResearchBenchmarkRequest(
        variants=["llm_pcf_rag", "llm_pcf_rag_verified"],
        repetitions=5,
        bootstrap_samples=100,
        seed=20260715,
        persist_artifact=False,
    ))
    comparison = paired["bootstrap_comparisons"][0]
    assert comparison["comparison"] == "llm_pcf_rag_verified - llm_pcf_rag"
    assert comparison["metrics"]["physics_violation_rate_delta"]["status"] == "ok"
    assert comparison["metrics"]["physics_violation_rate_delta"]["ci95"] is not None
    pcf_rows = [item for item in paired["runs"] if item["variant"] == "llm_pcf_rag"]
    verified_rows = [item for item in paired["runs"] if item["variant"] == "llm_pcf_rag_verified"]
    assert [item["raw_answer"] for item in pcf_rows] == [item["raw_answer"] for item in verified_rows]
    assert all(item["generation_reused_from"] for item in verified_rows)
    assert paired["design"]["model_call_count"] == 0

    monkeypatch.setenv("LLM_PROVIDER", "openai_compatible")
    monkeypatch.setenv("LLM_API_KEY", "test-only")
    monkeypatch.setenv("LLM_MODEL", "openrouter/free")
    try:
        manager.llm_grounding_benchmark(LLMResearchBenchmarkRequest(
            variants=["llm_pcf_rag"],
            repetitions=1,
            allow_online_llm=True,
            require_fixed_model=True,
            allow_dynamic_router=False,
            persist_artifact=False,
        ))
    except ValueError as exc:
        assert "fixed LLM model id" in str(exc)
    else:
        raise AssertionError("dynamic router must be rejected for reproducible runs")
