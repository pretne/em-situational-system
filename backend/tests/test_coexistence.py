import json
import math

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.api.coexistence import router
from app.models.coexistence import CoexistenceDraftRequest, CoexistenceScenario
from app.services.coexistence import emission_segments, reference_scenario, run_study
from app.services.coexistence_workflow import configure_study
from app.services.llm_gateway import LLMConfig, LLMGateway
from scripts import run_coexistence_study
from scripts.run_coexistence_study import _load_manual_results, _paired_attempts, load_cases, simulated_generator, write_manual_packet


def test_emission_power_is_conserved_and_passband_integral_matches_hand_calculation():
    scenario = reference_scenario("out_of_band")
    segments = emission_segments(scenario.other)
    assert sum(row.power_mw for row in segments) == pytest.approx(1000)
    result = run_study(scenario)
    first = result["samples"][0]
    assert result["main_overlap_mhz"] == 0
    segment = next(row for row in first["spectrum"] if row["source"] == "system_b" and row["high_mhz"] == 12195)
    # The lower shoulder starts at 11995 MHz. Its overlap with 11975–12025 MHz is 30 MHz.
    assert first["interference_dbm"] == pytest.approx(segment["psd_dbm_per_mhz"] + 10 * math.log10(30))
    assert first["contributions"][0]["component"] == "out_of_band"
    assert (first["contributions"][0]["source_band"], first["contributions"][0]["receiver_band"]) == ("upper", "lower")


def test_four_controls_have_expected_interference_and_sinr():
    results = {case: run_study(reference_scenario(case))["samples"][0]
               for case in ("reference", "co_channel", "adjacent", "out_of_band")}
    assert results["reference"]["interference_dbm"] is None
    assert results["co_channel"]["contributions"][0]["component"] == "in_band"
    assert results["adjacent"]["contributions"][0]["source_band"] == "lower"
    assert results["co_channel"]["sinr_db"] < results["out_of_band"]["sinr_db"] < results["adjacent"]["sinr_db"] < results["reference"]["sinr_db"]


def test_workflow_repairs_schema_error_then_invisible_geometry():
    scenario = reference_scenario("adjacent")
    request = CoexistenceDraftRequest(prompt="创建邻频场景", expected_case="adjacent")
    result = configure_study(request, generate=simulated_generator(scenario))
    assert [[issue["code"] for issue in a["issues"]] for a in result["attempts"]] == [
        ["greater_than_equal"], ["desired_not_visible"], [],
    ]
    assert result["ready"] and result["draft"] == scenario.model_dump()


def test_validated_blocks_wrong_case_but_direct_attempts_simulation():
    candidate = reference_scenario("co_channel").model_dump()

    def generate(_instructions, _task):
        return {"mode": "simulated", "answer": json.dumps(candidate)}

    for method, executed in (("llm_direct", True), ("llm_validated", False)):
        request = CoexistenceDraftRequest(prompt="创建邻频场景", expected_case="adjacent", method=method)
        attempt = configure_study(request, generate=generate)["attempts"][0]
        assert attempt["executed"] is executed
        assert attempt["issues"][0]["code"] == "case_mismatch"


def test_route_accepts_reference_configuration_and_rejects_invalid_channel():
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    endpoint = "/api/v1/research/coexistence"
    settings = client.get(f"{endpoint}/reference/out_of_band").json()
    assert CoexistenceScenario.model_validate(settings)
    response = client.post(f"{endpoint}/simulate", json=settings)
    assert response.status_code == 200
    assert response.json()["samples"][0]["interference_dbm"] < 0
    settings["desired"]["channel"]["band"] = "upper"
    assert client.post(f"{endpoint}/simulate", json=settings).status_code == 422


def test_model_json_can_be_fenced_and_nonfinite_numbers_are_rejected():
    scenario = reference_scenario("reference")
    request = CoexistenceDraftRequest(prompt="只开启系统 A", expected_case="reference", method="llm_direct")
    fenced = "```json\n" + scenario.model_dump_json() + "\n```"
    assert configure_study(request, generate=lambda *_: {"mode": "simulated", "answer": fenced})["ready"]
    invalid = fenced.replace('"power_dbm":30.0', '"power_dbm":NaN')
    result = configure_study(request, generate=lambda *_: {"mode": "simulated", "answer": invalid})
    assert result["draft"] is None and result["attempts"][0]["issues"][0]["code"] == "invalid_json"


def test_feedback_cannot_move_fixed_station_to_make_study_pass():
    safe_draft = reference_scenario("adjacent").model_dump()
    fixed_draft = {**safe_draft, "receiver_latitude_deg": 75}
    supplied_drafts = iter([fixed_draft, safe_draft, safe_draft])

    def generate(*_):
        return {"mode": "simulated", "answer": json.dumps(next(supplied_drafts))}

    request = CoexistenceDraftRequest(prompt="固定接收站在北纬 75 度", expected_case="adjacent",
                                     fixed_parameters={"receiver_latitude_deg": 75})
    result = configure_study(request, generate)
    assert not result["ready"]
    assert [attempt["executed"] for attempt in result["attempts"]] == [True, False, False]
    assert [attempt["issues"][0]["code"] for attempt in result["attempts"]] == [
        "desired_not_visible", "fixed_parameter_changed", "fixed_parameter_changed",
    ]


@pytest.mark.parametrize("fixed", [
    {"unknown": 1}, {"steps": 0}, {"steps": 2.5}, {"other": None, "other.power_dbm": 30},
    {"desired.channel.band": "middle"}, {"desired.channel.center_mhz": "12000"},
])
def test_fixed_parameters_reject_unknown_paths_and_invalid_values(fixed):
    with pytest.raises(ValueError):
        CoexistenceDraftRequest(prompt="创建参考场景", expected_case="reference", fixed_parameters=fixed)


def test_model_requests_clarification_without_repeating_conflicting_prompt():
    request = CoexistenceDraftRequest(prompt="B 应关闭且同时发送", expected_case="reference")
    result = configure_study(request, lambda *_: {"mode": "simulated", "answer": '{"status":"needs_clarification"}'})
    assert not result["ready"] and len(result["attempts"]) == 1
    assert result["attempts"][0]["issues"][0]["code"] == "needs_clarification"


def test_paired_methods_receive_same_initial_draft_and_duration():
    case = load_cases("formal")[0]
    calls = []
    generate = simulated_generator(case.reference)

    def record(instructions, task):
        calls.append(json.loads(task))
        return generate(instructions, task)

    results = list(_paired_attempts(case, 1, record))
    first = [detail["attempts"][0] for _, detail in results]
    assert len(calls) == 3  # One first generation plus two feedback calls.
    assert first[0]["draft"] == first[1]["draft"] == first[2]["draft"]
    assert first[0]["generation_sec"] == first[1]["generation_sec"] == first[2]["generation_sec"]
    assert [row["full_task_met"] for row, _ in results] == [False, False, True]


def test_manual_packet_excludes_answers_and_import_requires_matching_dataset(tmp_path):
    cases = load_cases("formal")
    assert len(cases) == 12
    write_manual_packet(tmp_path, cases)
    tasks = json.loads((tmp_path / "tasks.json").read_text(encoding="utf-8"))
    assert all(set(task) == {"case_id", "request", "expected_case", "fixed_parameters"} for task in tasks["tasks"])
    path = tmp_path / "submission_template.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert all(row["draft"] is None for row in payload["submissions"])
    payload["submissions"] = [{"case_id": cases[0].id, "participant": "P01", "elapsed_sec": 110,
                              "draft": cases[0].reference.model_dump()}]
    path.write_text(json.dumps(payload), encoding="utf-8")
    assert _load_manual_results(path, cases)[0]["elapsed_sec"] == 110
    with pytest.raises(ValueError, match="different dataset"):
        _load_manual_results(path, load_cases("smoke"))


def test_online_auth_failure_stops_after_one_shared_request(tmp_path, monkeypatch):
    calls = []

    def reject(_request):
        calls.append(True)
        return httpx.Response(403, json={"error": {"code": "SUBSCRIPTION_NOT_FOUND", "message": "Private provider details"}})

    gateway = LLMGateway(LLMConfig("openai_compatible", "test-key", "https://example.invalid/v1", "test-model"),
                         client_factory=lambda **kwargs: httpx.Client(transport=httpx.MockTransport(reject), **kwargs))
    monkeypatch.setattr(run_coexistence_study, "generate_study_config", lambda *_: gateway.chat([]))
    assert run_coexistence_study.run_benchmark(tmp_path, "online", 2, {}, suite="formal") == "http_403"
    assert len(calls) == 1
    manifest = json.loads((tmp_path / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["completed"] is False and manifest["blocked_by"] == "http_403"
    assert manifest["blocked_provider_code"] == "SUBSCRIPTION_NOT_FOUND"
    audit = (tmp_path / "attempts.json").read_text(encoding="utf-8")
    assert "SUBSCRIPTION_NOT_FOUND" in audit and "Private provider details" not in audit
