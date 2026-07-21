"""Test suite for EMS platform."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.models.schemas import CompletionRequest, DataMode, ExperimentConfig, ForecastRequest
from app.services.data_source import DataSourceService
from app.services.experiments import ExperimentService
from app.services.scenario_manager import SimulationManager
from app.services.spectrum import classify_spectrum_relation, freq_overlap




def test_manager_defaults_to_online_mode():
    mgr = SimulationManager()
    assert mgr.current_mode == DataMode.ONLINE
    assert mgr.mode_paths[mgr.current_mode] == "tle_online_v0.json"


@pytest.fixture
def manager():
    mgr = SimulationManager()
    path = Path(__file__).resolve().parents[2] / "data" / "scenarios" / "demo_leo_v0.json"
    mgr.load_scenario(path)
    return mgr


def test_scenario_loads(manager):
    assert manager.scenario is not None
    assert len(manager.satellites) == 50


def test_demo_leo_v1_inventory(manager):
    scenario = manager.load_scenario("demo_leo_v1.json")
    assert len(manager.satellites) == 50
    assert len(scenario.ground_stations) == 6
    assert len(scenario.jammers) == 6
    assert len({source.source_type for source in scenario.jammers}) == 5
    assert all(source.action_radius_km is not None for source in scenario.jammers)
    assert manager.step().links


def test_simulation_step(manager):
    snap = manager.step()
    assert snap.timestamp is not None
    assert len(snap.links) > 0


def test_sparse_completion(manager):
    snap = manager.complete_situational(CompletionRequest(observation_rate=0.25))
    assert snap.spectrum_grid.completed

    pc_snap = manager.complete_situational(CompletionRequest(observation_rate=0.25, method="pc_mae"))
    assert pc_snap.spectrum_grid.completed
    assert "pc_mae" in pc_snap.spectrum_grid.completion_method
    assert pc_snap.spectrum_grid.constraint_pass_rate >= 0
    assert isinstance(pc_snap.spectrum_grid.violations, list)


def test_freq_overlap():
    assert freq_overlap(14e9, 100e6, 14e9, 100e6) == 100e6
    assert classify_spectrum_relation(14e9, 100e6, 14e9, 100e6) == "co_channel"


def test_prediction(manager):
    for _ in range(5):
        manager.step()
    from app.models.schemas import PredictionRequest

    pred = manager.predict(PredictionRequest(horizon_sec=60, method="dynamic_graph_trend"))
    assert pred["horizon_sec"] == 60
    assert "link_predictions" in pred
    assert pred["method_used"] in {"dynamic_graph_trend", "orbit_extrapolation+historical_trend"}
    assert "graph_features" in pred
    assert "risk_transition" in pred
    trend = manager.predict(PredictionRequest(horizon_sec=60, method="orbit_trend"))
    assert trend["method_used"] == "orbit_extrapolation+historical_trend"


def test_switch_data_mode(manager, monkeypatch, tmp_path):
    tle_text = "ISS\n1 25544U 98067A   24169.50000000  .00016717  00000+0  10270-3 0  9990\n2 25544  51.6410 281.2065 0004932 146.5159 300.8432 15.50000000000019\n"

    class OkResponse:
        text = tle_text

        @staticmethod
        def raise_for_status():
            return None

    monkeypatch.setattr("app.services.data_source.httpx.get", lambda *args, **kwargs: OkResponse())
    manager.data_source_service = DataSourceService(cache_dir=tmp_path)
    mode = manager.set_mode(DataMode.ONLINE)
    assert mode.mode == DataMode.ONLINE
    assert mode.scenario_path == "tle_online_v0.json"
    assert mode.data_sources
    assert mode.data_sources[0].source_type == "online_tle"

    mode = manager.set_mode(DataMode.SIMULATION)
    assert mode.mode == DataMode.SIMULATION
    assert mode.scenario_path == "demo_leo_v0.json"
    assert manager.scenario is not None
    assert manager.scenario.constellation["type"] == "walker"


def test_experiment_run_and_manual_cleanup(tmp_path):
    service = ExperimentService(storage_dir=tmp_path, enable_persistence=False)
    run = service.create_experiment(ExperimentConfig(
        name="pytest_validation",
        scenario_paths=["demo_leo_v0.json"],
        observation_rates=[0.25],
        prediction_horizons_sec=[60],
        completion_methods=["kriging", "idw"],
        simulation_steps=4,
        step_delta_sec=5,
        export_formats=["json", "csv"],
    ))
    finished = service.run_experiment(run.experiment_id)

    assert finished.total_cases == 1
    assert finished.completed_cases == 1
    assert finished.cases
    assert finished.summary.total_cases == 1
    assert finished.summary.best_completion_method in {"kriging", "idw"}
    assert all(Path(item.file_path).exists() for item in finished.exports)

    replay = service.replay_case(finished.experiment_id, finished.cases[0].case_id)
    assert replay["time_series"]
    assert replay["comparison"]

    progress = service.get_progress(finished.experiment_id)
    assert progress["completed_cases"] == 1
    assert progress["total_cases"] == 1

    result_dir = Path(finished.result_dir)
    assert result_dir.exists()
    deleted = service.delete_experiment(finished.experiment_id)
    assert deleted["deleted"] is True
    assert not result_dir.exists()
    assert service.list_experiments() == []


def test_clear_experiments(tmp_path):
    service = ExperimentService(storage_dir=tmp_path, enable_persistence=False)
    for index in range(2):
        service.create_experiment(ExperimentConfig(name=f"exp_{index}", scenario_paths=["demo_leo_v0.json"]))
    assert len(service.list_experiments()) == 2
    cleared = service.clear_experiments()
    assert cleared["deleted"] is True
    assert service.list_experiments() == []


def test_heal_stale_running_experiment(tmp_path):
    experiments_dir = Path(__file__).resolve().parents[2] / "data" / "experiments"
    candidates = sorted(experiments_dir.glob("*/run.json"))
    if not candidates:
        pytest.skip("Run an experiment locally before testing stale experiment recovery.")

    payload = json.loads(candidates[-1].read_text(encoding="utf-8"))
    experiment_id = payload["experiment_id"]
    target_dir = tmp_path / experiment_id
    target_dir.mkdir(parents=True, exist_ok=True)
    payload["result_dir"] = str(target_dir)
    payload["status"] = "running"
    payload["finished_at"] = None
    payload["exports"] = []
    (target_dir / "run.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")

    service = ExperimentService(storage_dir=tmp_path, enable_persistence=False)
    run = service.get_experiment(experiment_id)

    assert run.status.value == "completed"
    assert run.finished_at is not None
    assert run.summary.total_cases == run.total_cases
    assert len(run.exports) == len(run.config.export_formats)
    assert {item.format for item in run.exports} == set(run.config.export_formats)


def test_online_tle_cache_fallback(tmp_path, monkeypatch):
    service = DataSourceService(cache_dir=tmp_path)
    tle_text = "ISS\n1 25544U 98067A   24169.50000000  .00016717  00000+0  10270-3 0  9990\n2 25544  51.6410 281.2065 0004932 146.5159 300.8432 15.50000000000019\n"

    class OkResponse:
        text = tle_text

        @staticmethod
        def raise_for_status():
            return None

    monkeypatch.setattr("app.services.data_source.httpx.get", lambda *args, **kwargs: OkResponse())
    first_text, first_info = service.resolve_tle("https://example.com/tle.txt", tmp_path)
    assert first_text == tle_text
    assert first_info.cache_status == "fresh"

    def fail_fetch(*args, **kwargs):
        raise RuntimeError("network unavailable")

    monkeypatch.setattr("app.services.data_source.httpx.get", fail_fetch)
    cached_text, cached_info = service.resolve_tle("https://example.com/tle.txt", tmp_path)
    assert cached_text == tle_text
    assert cached_info.cache_status == "stale_fallback"






def test_real_external_spectrum_and_jammer_import(tmp_path):
    spectrum = tmp_path / "spectrum.csv"
    spectrum.write_text(
        "timestamp,freq_hz,power_dbm\n"
        "2026-06-16T12:00:00Z,14000000000,-70.0\n"
        "2026-06-16T12:00:00Z,26000000000,-82.0\n",
        encoding="utf-8",
    )
    jammers = tmp_path / "jammers.json"
    jammers.write_text(json.dumps([
        {
            "id": "real_jam_1",
            "name": "Imported jammer",
            "source_type": "ground_fixed",
            "jamming_style": "co_channel",
            "latitude": 39.7,
            "longitude": 116.2,
            "altitude_m": 0,
            "tx_power_dbm": 42,
            "center_freq_hz": 14000000000,
            "bandwidth_hz": 50000000,
            "antenna_gain_dbi": 10,
        }
    ]), encoding="utf-8")
    scenario = tmp_path / "real_scenario.json"
    scenario.write_text(json.dumps({
        "scenario_id": "real_external_pytest",
        "name": "Real external pytest",
        "epoch": "2026-06-16T12:00:00Z",
        "time_step_sec": 10,
        "simulation_duration_sec": 60,
        "constellation": {
            "type": "walker",
            "planes": 1,
            "sats_per_plane": 2,
            "altitude_km": 550,
            "inclination_deg": 53,
        },
        "ground_stations": [{
            "id": "gs_test",
            "name": "Test GS",
            "latitude": 39.9042,
            "longitude": 116.4074,
            "altitude_m": 50,
            "antenna_gain_dbi": 35,
            "visible_elevation_deg": 0,
        }],
        "default_links": {
            "isl_center_freq_hz": 26000000000,
            "isl_bandwidth_hz": 500000000,
            "isl_tx_power_dbm": 20,
            "sgl_center_freq_hz": 14000000000,
            "sgl_bandwidth_hz": 200000000,
            "sgl_tx_power_dbm": 30,
        },
        "jammers": [],
        "external_sources": {
            "tolerance_sec": 60,
            "spectrum_observations": {"source": spectrum.name},
            "jammers": {"source": jammers.name, "mode": "append"},
        },
    }), encoding="utf-8")

    mgr = SimulationManager()
    mgr.load_scenario(scenario)
    snap = mgr.get_snapshot()

    assert len(mgr.scenario.jammers) == 1
    assert len(mgr.get_data_sources()) == 2
    assert snap.spectrum_grid.completion_method == "real_observation"
    assert sum(snap.spectrum_grid.observed_mask) == 2
    assert any(abs(power + 70.0) < 1e-6 for power in snap.spectrum_grid.power_dbm)


def test_enhanced_link_budget_and_spectrum_resources(manager):
    snap = manager.get_snapshot()
    visible = [link for link in snap.links if link.visible]
    assert visible
    link = visible[0]
    assert link.propagation_loss["total_loss_db"] >= link.propagation_loss["free_space_loss_db"]
    assert "capacity_mbps" in link.performance_metrics
    assert "availability_percent" in link.performance_metrics
    assert "passed" in link.physical_consistency
    assert snap.spectrum_resources["summary"]["allocation_count"] >= len(visible[:1])
    assert "conflicts" in snap.spectrum_resources
    assert snap.situation_heatmap["summary"]["hotspot_count"] >= 0
    assert snap.kpi["visible_links"] == len(visible)


def test_forecast_agent_and_batch_export(manager):
    for _ in range(2):
        manager.step()
    from app.models.schemas import AgentChatRequest, ForecastRequest

    forecast = manager.forecast(ForecastRequest(horizons_s=[30, 60]))
    assert len(forecast["multi_scale"]) == 2
    assert forecast["multi_scale"][0]["horizon_sec"] == 30

    answer = manager.agent_chat(AgentChatRequest(question="为什么当前链路风险升高？"))
    assert answer["mode"] in {"offline", "online"}
    assert answer["answer"]
    assert "recommendations" in answer

    batch = manager.batch_export(start_sec=0, end_sec=10, step_sec=10)
    assert batch["mode"] == "offline-batch"
    assert len(batch["items"]) == 2


def test_analysis_scope_and_capabilities(manager):
    from app.models.schemas import AnalysisScopeRequest

    result = manager.configure_analysis_scope(AnalysisScopeRequest(region="global"))
    assert result["status"] == "ok"
    assert result["analysis_scope"]["region"] == "global"
    capabilities = manager.capabilities()
    assert "P.525" in capabilities["propagation"]
    assert "/agent/chat" in capabilities["apis"]


def test_interference_style_orbit_and_reference_interfaces(manager, tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.feedback.FEEDBACK_STORE", tmp_path / "feedback.jsonl")
    monkeypatch.setattr("app.services.scenario_manager.FEEDBACK_STORE", tmp_path / "feedback.jsonl", raising=False)

    generated = manager.generate_constellation({"satellite_count": 12, "planes": 3, "altitude_km": 560, "inclination_deg": 54})
    assert generated["status"] == "ok"
    assert generated["satellite_count"] == 12
    assert manager.orbit_catalog()["orbit_source"]["type"] == "walker"

    tle_text = "ISS\n1 25544U 98067A   24169.50000000  .00016717  00000+0  10270-3 0  9990\n2 25544  51.6410 281.2065 0004932 146.5159 300.8432 15.50000000000019\n"
    loaded_tle = manager.load_tle_catalog({"tle_text": tle_text})
    assert loaded_tle["satellite_count"] == 1
    assert manager.tle_catalog()["count"] == 1

    loaded_orbit = manager.load_orbital_elements({"orbital_elements": [{"id": "orb_a", "altitude_km": 600, "inclination_deg": 55, "raan_deg": 10, "mean_anomaly_deg": 20}]})
    assert loaded_orbit["satellite_count"] == 1
    assert manager.orbit_catalog()["orbital_elements_catalog"]["count"] == 1

    refs = manager.itu_references()
    assert "ITU-R P.525" in refs["propagation_standards"]
    assert "ITU-R SM.328" in refs["spectrum_standards"]

    feedback = manager.submit_feedback({"link_id": "orb_a", "label": "moderate", "notes": "pytest"})
    assert feedback["status"] == "accepted"
    assert manager.feedback_samples()["count"] >= 1

    query = manager.query_view({"view": "heatmap"})
    assert "situation_heatmap" in query



def test_research_experiment_methods(tmp_path):
    service = ExperimentService(storage_dir=tmp_path, enable_persistence=False)
    run = service.create_experiment(ExperimentConfig(
        name="research_methods",
        scenario_paths=["demo_leo_v0.json"],
        observation_rates=[0.25],
        prediction_horizons_sec=[60],
        completion_methods=["kriging", "pc_mae"],
        prediction_method="dynamic_graph_trend",
        simulation_steps=4,
        export_formats=["json"],
    ))
    finished = service.run_experiment(run.experiment_id)
    assert finished.completed_cases == 1
    methods = {entry.completion_method for entry in finished.cases[0].comparison}
    assert "pc_mae" in methods
    row = next(entry for entry in finished.cases[0].comparison if entry.completion_method == "pc_mae")
    assert row.metrics.constraint_pass_rate >= 0
    assert row.metrics.prediction_mae_sinr_db >= 0
    assert row.metrics.counterfactual_recommendation_effectiveness >= 0
    assert "physics-constrained" in finished.summary.generated_summary


def test_analysis_scope_filters_snapshot_links(manager):
    from app.models.schemas import AnalysisScopeRequest

    baseline = manager.get_snapshot()
    manager.configure_analysis_scope(AnalysisScopeRequest(region="sgl"))
    scoped = manager.get_snapshot()
    assert scoped.kpi["analysis_scope_applied"] is True
    assert all(link.link_type.value == "sgl" for link in scoped.links)
    assert len(scoped.links) <= len(baseline.links)


def test_agent_online_openai_compatible_fallback_path(manager, monkeypatch):
    from app.models.schemas import AgentChatRequest

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": "在线解释：当前链路风险由 SINR 和干扰源共同驱动。"}}]}

    class FakeClient:
        def __init__(self, timeout):
            self.timeout = timeout

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def post(self, url, json, headers):
            assert url.endswith("/chat/completions")
            assert headers["Authorization"] == "Bearer test-key"
            assert "messages" in json
            return FakeResponse()

    monkeypatch.setenv("LLM_PROVIDER", "openai_compatible")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("LLM_MODEL", "unit-test-model")
    monkeypatch.setenv("LLM_WIRE_API", "chat_completions")
    monkeypatch.setattr("app.services.agent.httpx.Client", FakeClient)

    answer = manager.agent_chat(AgentChatRequest(question="解释当前风险", include_context=True))
    assert answer["mode"] == "online"
    assert answer["model"] == "unit-test-model"
    assert "在线解释" in answer["answer"]
    assert answer["evidence"]



def test_agent_tool_orchestration_and_rag_offline(manager, monkeypatch):
    from app.models.schemas import AgentChatRequest

    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    for _ in range(2):
        manager.step()

    answer = manager.agent_chat(AgentChatRequest(question="请解释未来30/60秒预测趋势、频谱冲突和下游告警建议"))

    assert answer["mode"] == "offline"
    assert "模型计算事实" in answer["answer"]
    assert "规则/知识推断" in answer["answer"]
    assert "大模型建议" in answer["answer"]
    evidence_types = {item.get("type") for item in answer["evidence"]}
    assert "link_fact" in evidence_types
    assert "forecast" in evidence_types
    assert "spectrum_conflicts" in evidence_types
    assert "downstream_payload" in evidence_types
    assert answer["knowledge"]
    assert answer["guardrails"]["llm_role"] == "explanation_and_decision_support_only"
    assert "test-key" not in json.dumps(answer, ensure_ascii=False)


def test_agent_online_prompt_receives_tool_context(manager, monkeypatch):
    from app.models.schemas import AgentChatRequest

    captured = {}

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": "在线解释：已按事实、规则和建议分层说明。"}}]}

    class FakeClient:
        def __init__(self, timeout):
            self.timeout = timeout

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def post(self, url, json, headers):
            captured["url"] = url
            captured["payload"] = json
            captured["headers"] = headers
            return FakeResponse()

    monkeypatch.setenv("LLM_PROVIDER", "openai_compatible")
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_BASE_URL", "https://example.invalid/v1")
    monkeypatch.setenv("LLM_MODEL", "unit-test-model")
    monkeypatch.setenv("LLM_WIRE_API", "chat_completions")
    monkeypatch.setattr("app.services.agent.httpx.Client", FakeClient)

    answer = manager.agent_chat(AgentChatRequest(question="生成预测、频谱冲突和报告摘要"))

    assert answer["mode"] == "online"
    assert answer["guardrails"]["deterministic_sources"]
    context_messages = "\n".join(item["content"] for item in captured["payload"]["messages"] if item["role"] == "system")
    assert "工具上下文" in context_messages
    assert "知识规则" in context_messages
    assert "LLM_API_KEY" not in context_messages
    assert captured["headers"]["Authorization"] == "Bearer test-key"
def test_query_view_additional_aggregations(manager):
    kpi = manager.query_view({"view": "kpi"})
    assert "kpi" in kpi
    assert "full_counts" in kpi

    conflicts = manager.query_view({"view": "conflicts", "limit": 5})
    assert "conflicts" in conflicts
    assert conflicts["count"] >= len(conflicts["conflicts"])

    refs = manager.query_view({"view": "itu"})
    assert "propagation_standards" in refs

    timed = manager.query_view({"view": "snapshot", "time_s": 30})
    assert "timestamp" in timed
    assert timed["scenario_id"] == manager.scenario.scenario_id


def test_timeline_snapshot_uses_scenario_epoch_after_realtime_sync(manager):
    from datetime import timedelta

    manager.current_time = manager.scenario.epoch + timedelta(days=3)
    timed = manager.query_view({"view": "snapshot", "time_s": 60})

    assert timed["timestamp"].replace("Z", "+00:00") == (manager.scenario.epoch + timedelta(seconds=60)).isoformat()


def test_timeline_snapshot_uses_current_scene_time_as_explicit_zero(manager):
    from datetime import timedelta

    scene_now = manager.scenario.epoch + timedelta(days=3)
    timed = manager.query_view({"view": "snapshot", "time_s": 3600, "base_time": scene_now.isoformat()})

    assert timed["timestamp"].replace("Z", "+00:00") == (scene_now + timedelta(hours=1)).isoformat()


def test_inter_compat_payload_helpers(manager):
    from app.api.routes import _inter_snapshot_payload, _snapshot_json
    from app.services.scenario_manager import sim_manager

    scenario_path = Path(__file__).resolve().parents[2] / "data" / "scenarios" / "demo_leo_v0.json"
    sim_manager.load_scenario(scenario_path)
    from datetime import timedelta

    target_time = sim_manager.scenario.epoch + timedelta(hours=1)
    snapshot = sim_manager.query_view({"view": "snapshot", "time_s": 3600})
    payload = _inter_snapshot_payload(snapshot)

    assert payload["simulation_time_s"] >= 0
    assert payload["satellites"] == sim_manager.get_satellite_positions(at_time=target_time)
    assert "time_axis" in payload
    assert payload["links"]
    assert payload["sinr"]
    assert payload["spectrum_resources"]
    assert payload["prediction"]["multi_scale"]
    assert _snapshot_json()["scenario_id"]


def test_inter_compat_http_routes(manager):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.services.scenario_manager import sim_manager

    scenario_path = Path(__file__).resolve().parents[2] / "data" / "scenarios" / "demo_leo_v0.json"
    sim_manager.load_scenario(scenario_path)
    client = TestClient(app)

    snapshot = client.get("/snapshot")
    assert snapshot.status_code == 200
    snapshot_data = snapshot.json()
    assert "simulation_time_s" in snapshot_data
    assert snapshot_data["links"]
    assert snapshot_data["prediction"]["multi_scale"]

    sinr = client.get("/get_sinr")
    assert sinr.status_code == 200
    assert sinr.json()["sinr"]

    propagation = client.get("/get_propagation?limit=3")
    assert propagation.status_code == 200
    propagation_data = propagation.json()
    assert propagation_data["summary"]["sampled_links"] == 3
    assert "propagation" in propagation_data

    sparse = client.get("/sparse/completion")
    assert sparse.status_code == 200
    assert "spectrum_completion" in sparse.json()

    capabilities = client.get("/capabilities")
    assert capabilities.status_code == 200
    assert "orbit_inputs" in capabilities.json()

    orbit = client.get("/orbit/catalog")
    assert orbit.status_code == 200
    assert orbit.json()["satellite_count"] > 0

    forecast = client.post("/prediction/forecast", json={"horizons_s": [30, 60]})
    assert forecast.status_code == 200
    assert len(forecast.json()["multi_scale"]) == 2

    query = client.post("/query", json={"view": "links"})
    assert query.status_code == 200
    assert query.json()["links"]





def test_inter_function_depth_alignment_outputs(manager):
    snap = manager.get_snapshot()
    visible = [link for link in snap.links if link.visible]
    assert visible
    link = visible[0]
    assert "references" in link.propagation_loss
    assert {"snr_db", "sinr_db", "inr_db", "ber", "capacity_mbps", "availability_percent"}.issubset(link.performance_metrics)
    assert "passed" in link.physical_consistency

    assert snap.jammers
    jammer = snap.jammers[0]
    assert "standardized_parameters" in jammer
    assert "working_frequency_hz" in jammer["standardized_parameters"]

    resources = snap.spectrum_resources
    assert "composite_interference" in resources
    assert "risk_explanations" in resources
    assert "conflict_types" in resources["summary"]
    if resources["conflicts"]:
        assert "conflict_type" in resources["conflicts"][0]

    filtered = manager.spectrum_resources(link_type="isl", risk_min=0)
    assert "filtered_allocation_count" in filtered["summary"]
    assert "filtered_conflict_count" in filtered["summary"]

    heatmap = snap.situation_heatmap
    assert heatmap["summary"]["rem_method"] == "physics_constrained_radio_environment_map"
    if heatmap["cells"]:
        assert "dominant_frequency_hz" in heatmap["cells"][0]
        assert "uncertainty" in heatmap["cells"][0]

    forecast = manager.forecast(ForecastRequest(horizons_s=[30, 60]))
    assert "future_high_risk_links" in forecast
    assert "high_risk_frequency_bands_hz" in forecast
    assert "high_risk_spatial_regions" in forecast
    assert "prediction_confidence" in forecast

    report = manager.report_export()
    assert "affected_links" in report
    assert "risk_statistics" in report
    assert "spectrum_conflict_summary" in report
    assert "jammer_impact_ranking" in report


def test_cognitive_decision_support_layer(manager):
    for _ in range(2):
        manager.step()

    explain = manager.cognitive_explain({})
    assert explain["status"] == "ok"
    assert explain["evidence_chain"]
    assert explain["guardrails"]["no_direct_control"] is True
    assert explain["knowledge"]

    what_if = manager.cognitive_what_if({"frequency_shift_hz": 200e6, "jammer_power_delta_db": 6})
    assert what_if["simulation_mode"] == "non_mutating_counterfactual"
    assert "baseline" in what_if
    assert "counterfactual" in what_if
    assert "affected_links" in what_if["counterfactual"]
    assert what_if["candidate_actions"]
    assert "pareto_front" in what_if
    assert what_if["candidate_actions"][0]["no_direct_control"] is True
    assert what_if["guardrails"]["requires_external_confirmation"] is True

    recommend = manager.cognitive_recommend({})
    assert recommend["status"] == "ok"
    assert recommend["recommendations"]
    assert recommend["candidate_actions"]
    assert recommend["pareto_front"]
    assert recommend["guardrails"]["no_direct_control"] is True

    capabilities = manager.capabilities()
    assert "/cognitive/explain" in capabilities["apis"]
    assert "/cognitive/what-if" in capabilities["cognitive"]["interfaces"]
    assert "pc_mae" in capabilities["cognitive"]["research_methods"]


def test_cognitive_http_routes(manager):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.services.scenario_manager import sim_manager

    scenario_path = Path(__file__).resolve().parents[2] / "data" / "scenarios" / "demo_leo_v0.json"
    sim_manager.load_scenario(scenario_path)
    client = TestClient(app)

    explain = client.post("/api/v1/cognitive/explain", json={})
    assert explain.status_code == 200
    assert explain.json()["evidence_chain"]

    what_if = client.post("/api/v1/cognitive/what-if", json={"frequency_shift_hz": 200000000})
    assert what_if.status_code == 200
    assert "counterfactual" in what_if.json()

    recommend = client.post("/api/v1/cognitive/recommend", json={})
    assert recommend.status_code == 200
    assert recommend.json()["recommendations"]

    compat = client.post("/cognitive/explain", json={})
    assert compat.status_code == 200
    assert compat.json()["guardrails"]["no_direct_control"] is True
def test_frontend_static_contracts_and_alignment_doc():
    import re

    root = Path(__file__).resolve().parents[2]
    index = (root / "frontend" / "static" / "index.html").read_text(encoding="utf-8")
    dashboard = (root / "frontend" / "static" / "js" / "pages" / "DashboardPage.js").read_text(encoding="utf-8")
    onclick_functions = set(re.findall(r'onclick="([A-Za-z_$][\w$]*)\(', index))
    exposed_block = dashboard.split("Object.assign(window,", 1)[1].split("});", 1)[0]
    missing = sorted(name for name in onclick_functions if name not in exposed_block)
    assert not missing

    assert "class=\"command-workspace\"" in index
    assert "class=\"globe-shell\"" in index
    assert "class=\"panel globe-inspector\"" in index
    assert "id=\"page-live\"" in index
    assert "id=\"page-experiment\"" in index
    assert "id=\"page-analysis\"" not in index
    assert "data-page=\"analysis\"" not in index
    assert "function generateConstellationFromUi" not in dashboard
    assert "function applyAnalysisScopeFromUi" not in dashboard
    assert "id=\"page-charts\"" in index
    assert "id=\"timelineRange\"" in index
    assert "data-spectrum-view=\"waterfall\"" in index
    assert "class=\"spectrum-view-actions\"" in index
    assert "id=\"spectrumFilterLinkType\"" in index
    assert "id=\"spectrumFilterRiskMin\"" in index
    assert "onclick=\"applySpectrumResourceFilters()\"" in index
    assert "onclick=\"exportBatchJson()\"" in index
    assert "onclick=\"exportReportJson()\"" in index
    assert "askAgentQuick" in index
    assert "moduleDrawer" not in index
    assert "module-drawer" not in index
    assert "mission-strip" not in index
    assert "mission-timebar" not in index
    assert "module-launcher" not in index
    assert "function renderSpectrumChart" in dashboard
    assert "function setSpectrumView" in dashboard
    assert "async function loadTimelineSnapshot" in dashboard
    assert "setTimelineUi(safeTime,`回放快照 / 步长 ${step}s`)" in dashboard
    assert "setTimelineUi(payload.time_axis?.time_s??safeTime" not in dashboard
    assert "function renderBudgetSummary" in dashboard
    assert "function renderSpectrumResourcePanel" in dashboard
    assert "function renderHeatmapPanel" in dashboard
    assert "async function applySpectrumResourceFilters" in dashboard
    assert "async function exportReportJson" in dashboard
    assert "function openModuleDrawer" not in dashboard
    assert "em-inter-snapshot" not in dashboard

    alignment = (root / "docs" / "EM_INTER_ALIGNMENT.md").read_text(encoding="utf-8")
    for phrase in ["inter-compatible", "实时 24 小时时间轴", "频谱四视图", "原有前端 UI 风格", "不新增模块抽屉", "链路预算", "频谱过滤", "风险溯源", "报告导出"]:
        assert phrase in alignment



def test_llm_gateway_response_contract_offline(manager, monkeypatch):
    from app.models.schemas import AgentChatRequest

    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    answer = manager.agent_chat(AgentChatRequest(question="为什么当前链路风险升高？"))

    assert answer["mode"] == "offline"
    assert answer["fallback_used"] is True
    assert "token_usage" in answer
    assert answer["confidence"] > 0
    assert answer["guardrails"]["no_direct_control"] is True


def test_llm_nl2scene_draft_and_validate(manager, monkeypatch):
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)

    draft = manager.llm_scenario_draft("生成50颗卫星、2个地面站、1个14GHz同频干扰源，功率42dBm", allow_online_llm=False)
    assert draft["fallback_used"] is True
    assert draft["validation"]["valid"] is True
    assert draft["draft"]["constellation"]["planes"] >= 1
    assert len(draft["draft"]["ground_stations"]) == 2
    assert len(draft["draft"]["jammers"]) == 1
    assert draft["guardrails"]["draft_only"] is True

    valid = manager.llm_scenario_validate(draft["draft"])
    assert valid["valid"] is True

    invalid_draft = json.loads(json.dumps(draft["draft"]))
    invalid_draft["jammers"][0]["center_freq_hz"] = 40e9
    invalid = manager.llm_scenario_validate(invalid_draft)
    assert invalid["valid"] is False
    assert any("12-28 GHz" in item["message"] for item in invalid["issues"])


def test_llm_causal_and_smart_report(manager, monkeypatch):
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    for _ in range(2):
        manager.step()

    report = manager.llm_causal_report({})
    assert report["status"] in {"ok", "empty"}
    assert report["guardrails"]["no_direct_control"] is True
    assert "token_usage" in report
    if report["status"] == "ok":
        assert report["contributions"]
        assert report["evidence_chain"]
        assert "counterfactual" in report

    smart = manager.llm_report({"focus": "current_situation"})
    assert smart["status"] == "ok"
    assert smart["report"]["affected_links"] is not None
    assert smart["guardrails"]["no_direct_control"] is True
    assert smart["fallback_used"] is True


def test_llm_http_routes(manager, monkeypatch):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.services.scenario_manager import sim_manager

    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    scenario_path = Path(__file__).resolve().parents[2] / "data" / "scenarios" / "demo_leo_v0.json"
    sim_manager.load_scenario(scenario_path)
    client = TestClient(app)

    draft = client.post("/api/v1/llm/scenario/draft", json={"prompt": "50颗卫星 1个地面站 1个14GHz同频干扰源"})
    assert draft.status_code == 200
    draft_data = draft.json()
    assert draft_data["validation"]["valid"] is True

    validation = client.post("/api/v1/llm/scenario/validate", json={"draft": draft_data["draft"]})
    assert validation.status_code == 200
    assert validation.json()["valid"] is True

    causal = client.post("/api/v1/llm/causal/report", json={})
    assert causal.status_code == 200
    assert causal.json()["guardrails"]["no_direct_control"] is True

    unsupported = client.post("/api/v1/llm/report", json={"focus": "pytest"})
    assert unsupported.status_code == 422

    smart = client.post("/api/v1/llm/report", json={"focus": "current_situation", "include_llm_narrative": False})
    assert smart.status_code == 200
    assert smart.json()["status"] == "ok"
