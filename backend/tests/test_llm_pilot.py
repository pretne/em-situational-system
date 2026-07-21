"""Acceptance contracts for the first-stage LLM demonstration loop."""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.llm_gateway import LLMConfig, LLMGateway
from app.services.nl2scene import compile_rule_based_draft, validate_scenario_draft
from app.services import scenario_manager as scenario_manager_module
from app.services.scenario_manager import SimulationManager


REQUIRED_GATEWAY_FIELDS = {
    "request_id",
    "generated_at",
    "mode",
    "provider",
    "model",
    "fallback_used",
    "latency_ms",
    "token_usage",
    "confidence",
    "evidence",
    "guardrails",
}


def _manager() -> SimulationManager:
    manager = SimulationManager()
    manager.load_scenario("demo_leo_v0.json")
    manager.step()
    return manager


def _online_config() -> LLMConfig:
    return LLMConfig(
        provider="openai_compatible",
        api_key="super-secret-test-key",
        base_url="https://example.invalid/v1",
        model="test-model",
        timeout_s=20,
        token_budget=6000,
    )


class _Response:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


def _client_factory(action, calls: list[int]):
    class Client:
        def __init__(self, timeout):
            assert timeout == 20

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def post(self, url, json, headers):
            calls.append(1)
            assert headers["Authorization"].endswith("super-secret-test-key")
            if isinstance(action, Exception):
                raise action
            if callable(action):
                return action()
            return _Response(action)

    return Client


def test_gateway_offline_contract_is_fast_and_secret_free():
    gateway = LLMGateway(LLMConfig("offline", "", "", "", 20, 6000))
    started = time.perf_counter()
    result = gateway.chat([{"role": "user", "content": "hello"}], fallback_answer="local", feature_name="contract_test")
    assert REQUIRED_GATEWAY_FIELDS <= result.keys()
    assert result["mode"] == "offline"
    assert result["answer"] == "local"
    assert result["latency_ms"] >= 0
    assert time.perf_counter() - started < 2
    assert "api_key" not in json.dumps(result).lower()


def test_gateway_online_success_contract():
    calls: list[int] = []
    payload = {
        "model": "provider-routed-model-v1",
        "system_fingerprint": "fp-test",
        "choices": [{"message": {"content": "evidence-only answer"}}],
        "usage": {"prompt_tokens": 4, "completion_tokens": 3, "total_tokens": 7},
    }
    gateway = LLMGateway(_online_config(), _client_factory(payload, calls))
    result = gateway.chat([{"role": "user", "content": "hello"}], fallback_answer="local", feature_name="contract_test")
    assert REQUIRED_GATEWAY_FIELDS <= result.keys()
    assert result["mode"] == "online"
    assert result["fallback_used"] is False
    assert result["token_usage"]["total_tokens"] == 7
    assert result["requested_model"] == "test-model"
    assert result["response_model"] == "provider-routed-model-v1"
    assert result["system_fingerprint"] == "fp-test"
    assert len(calls) == 1
    assert "super-secret-test-key" not in json.dumps(result)


def test_gateway_responses_api_contract():
    calls: list[dict] = []
    payload = {
        "model": "gpt-5.5-provider-build",
        "output": [
            {
                "type": "message",
                "content": [{"type": "output_text", "text": "grounded response"}],
            }
        ],
        "usage": {"input_tokens": 5, "output_tokens": 4, "total_tokens": 9},
    }

    class Client:
        def __init__(self, timeout):
            assert timeout == 20

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, tb):
            return False

        def post(self, url, json, headers):
            calls.append({"url": url, "json": json})
            return _Response(payload)

    config = LLMConfig(
        provider="openai",
        api_key="super-secret-test-key",
        base_url="https://example.invalid",
        model="gpt-5.5",
        wire_api="responses",
        reasoning_effort="xhigh",
        disable_response_storage=True,
    )
    result = LLMGateway(config, Client).chat(
        [{"role": "user", "content": "hello"}],
        fallback_answer="local",
        feature_name="responses_contract_test",
    )

    assert result["mode"] == "online"
    assert result["answer"] == "grounded response"
    assert result["token_usage"]["prompt_tokens"] == 5
    assert result["token_usage"]["completion_tokens"] == 4
    assert result["token_usage"]["total_tokens"] == 9
    assert calls[0]["url"] == "https://example.invalid/responses"
    assert calls[0]["json"]["input"] == [{"role": "user", "content": "hello"}]
    assert calls[0]["json"]["max_output_tokens"] == 1100
    assert calls[0]["json"]["reasoning"] == {"effort": "xhigh"}
    assert calls[0]["json"]["store"] is False


@pytest.mark.parametrize("status,expected_calls", [(429, 2), (500, 2), (400, 1)])
def test_gateway_http_error_retry_policy(status: int, expected_calls: int):
    calls: list[int] = []

    def action():
        response = httpx.Response(status, request=httpx.Request("POST", "https://example.invalid/v1/chat/completions"))
        return response

    gateway = LLMGateway(_online_config(), _client_factory(action, calls))
    result = gateway.chat([{"role": "user", "content": "hello"}], fallback_answer="local", feature_name="retry_test")
    assert result["fallback_used"] is True
    assert result["error_type"] == f"http_{status}"
    assert len(calls) == expected_calls
    assert "super-secret-test-key" not in json.dumps(result)


def test_gateway_timeout_retries_once_then_falls_back():
    calls: list[int] = []
    request = httpx.Request("POST", "https://example.invalid/v1/chat/completions")
    gateway = LLMGateway(_online_config(), _client_factory(httpx.ReadTimeout("late", request=request), calls))
    result = gateway.chat([{"role": "user", "content": "hello"}], fallback_answer="local", feature_name="timeout_test")
    assert result["error_type"] == "timeout"
    assert result["answer"] == "local"
    assert len(calls) == 2


@pytest.mark.parametrize("payload", [{}, {"choices": []}, {"choices": [{"message": {"content": ""}}]}, ["not", "an", "object"]])
def test_gateway_invalid_or_empty_response_falls_back_without_retry(payload):
    calls: list[int] = []
    gateway = LLMGateway(_online_config(), _client_factory(payload, calls))
    result = gateway.chat([{"role": "user", "content": "hello"}], fallback_answer="local", feature_name="invalid_response_test")
    assert result["fallback_used"] is True
    assert result["error_type"] == "invalid_response"
    assert len(calls) == 1


SUPPORTED_PROMPTS = [
    ("生成50颗卫星、2个地面站、1个14GHz同频干扰源，功率42dBm", 50),
    ("12颗卫星，3个轨道面，高度550km，倾角53度，0个干扰源", 12),
    ("24颗卫星、6个轨道面、1座地面站、2台扫频干扰机", 24),
    ("17颗卫星、1个地面站、1个点频干扰源", 17),
    ("64颗卫星，高度600，倾角45，Ka频段", 64),
    ("81颗卫星，9个轨道面，2个噪声干扰源", 81),
    ("Create 20 satellites, 4 planes, 2 ground stations, 1 jammer at 14GHz", 20),
    ("Create 30 satellites in 5 planes, altitude 700, inclination 60", 30),
    ("36 satellites, 6 planes, 3 ground stations, 0 jammers", 36),
    ("49 satellites, 7 planes, Ku band, power 35dBm, 1 jammer", 49),
    ("100颗卫星、10个轨道面、5个地面站", 100),
    ("1颗卫星、1个轨道面、1个地面站、0个干扰源", 1),
    ("121颗卫星、11个轨道面、2个机载脉冲干扰源", 121),
    ("32颗卫星、4个轨道面、1个舰载宽带干扰源", 32),
    ("48颗卫星、8个轨道面、1个移动扫频干扰源", 48),
    ("72颗卫星、9个轨道面、2个星载欺骗干扰源", 72),
    ("90颗卫星、10个轨道面、3个邻频干扰源，功率50dBm", 90),
    ("25颗卫星、5个轨道面、2个地面站、1个噪声干扰源", 25),
    ("27 satellites, 3 planes, altitude 500, inclination 40, 1 jammer", 27),
    ("40 satellites, 8 planes, 4 ground stations, 2 co-channel jammers", 40),
]


@pytest.mark.parametrize("prompt,expected_satellites", SUPPORTED_PROMPTS)
def test_nl2scene_supported_prompt_suite(prompt: str, expected_satellites: int):
    base = _manager().scenario
    draft, compilation = compile_rule_based_draft(prompt, base)
    validation = validate_scenario_draft(draft)
    assert compilation["supported"] is True
    assert validation["valid"] is True
    assert draft["constellation"]["planes"] * draft["constellation"]["sats_per_plane"] == expected_satellites


def test_nl2scene_prime_and_conflicting_plane_count_never_change_requested_total():
    base = _manager().scenario
    draft, compilation = compile_rule_based_draft("17颗卫星，4个轨道面", base)
    assert draft["constellation"]["planes"] * draft["constellation"]["sats_per_plane"] == 17
    assert any("无法" in item for item in compilation["pending_confirmations"])


@pytest.mark.parametrize("prompt", ["生成带时间线的50颗卫星", "50颗卫星部署在北纬35度", "生成红蓝对抗战术脚本"])
def test_nl2scene_unsupported_features_are_not_silently_accepted(prompt: str):
    service_result = _manager().llm_scenario_draft(prompt, allow_online_llm=False)
    assert service_result["compilation"]["supported"] is False
    assert service_result["validation"]["ready_for_confirmation"] is False
    assert service_result["validation"]["issues"]


@pytest.mark.parametrize("prompt,path", [("4000颗卫星", "prompt.satellite_count"), ("50颗卫星，121个轨道面", "prompt.planes"), ("50颗卫星，9个地面站", "prompt.ground_station_count"), ("50颗卫星，6个干扰源", "prompt.jammer_count")])
def test_nl2scene_out_of_range_prompt_is_field_addressable(prompt: str, path: str):
    result = _manager().llm_scenario_draft(prompt, allow_online_llm=False)
    assert result["validation"]["valid"] is False
    assert any(item["path"] == path for item in result["validation"]["issues"])


def test_evidence_attribution_is_deterministic_and_normalized(monkeypatch):
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    manager = _manager()
    first = manager.llm_causal_report({"include_llm_narrative": False})
    second = manager.llm_causal_report({"include_llm_narrative": False})
    assert first["method"] == "evidence_based_attribution"
    assert first["maturity"] == "prototype"
    assert first["counterfactual"] == second["counterfactual"]
    assert first["contributions"] == second["contributions"]
    if first["status"] == "ok":
        assert sum(item["contribution"] for item in first["contributions"]) == pytest.approx(1.0, abs=1e-6)
        assert first["contributions"][0]["factor"] == "spectrum_conflict"
        assert all(item["delta_sinr_db"] > 0 for item in first["contributions"])


def test_report_without_narrative_never_calls_online_model(monkeypatch):
    manager = _manager()
    monkeypatch.setenv("LLM_PROVIDER", "openai_compatible")
    monkeypatch.setenv("LLM_API_KEY", "configured-but-unused")

    def forbidden(*args, **kwargs):
        raise AssertionError("online chat must not run")

    monkeypatch.setattr(LLMGateway, "chat", forbidden)
    report = manager.llm_report({"focus": "current_situation", "include_llm_narrative": False})
    assert report["status"] == "ok"
    assert report["narrative_generated"] is False
    assert set(report["report"]) >= {"scene_time", "risk_summary", "affected_links", "spectrum_conflicts", "attribution", "prediction_trend", "recommendations", "limitations", "claims"}
    known_links = {link.link_id for link in manager.get_snapshot().links}
    for claim in report["report"]["claims"]:
        for source_id in filter(None, claim["source_ids"]):
            assert source_id in known_links or source_id == manager.scenario.scenario_id or source_id.startswith("jam_")


def test_selected_link_report_requires_and_preserves_known_link():
    manager = _manager()
    link_id = manager.get_snapshot().links[0].link_id
    report = manager.llm_report({"focus": "selected_link", "link_id": link_id, "include_llm_narrative": False})
    assert [item["link_id"] for item in report["report"]["affected_links"]] == [link_id]
    with pytest.raises(RuntimeError, match="link_id is required"):
        manager.llm_report({"focus": "selected_link", "include_llm_narrative": False})


def test_valid_nl2scene_draft_requires_explicit_confirmation_before_loading(monkeypatch, tmp_path):
    manager = _manager()
    draft = manager.llm_scenario_draft("生成50颗卫星、2个地面站、1个14GHz同频干扰源，功率42dBm", allow_online_llm=False)["draft"]
    with pytest.raises(RuntimeError, match="Explicit user confirmation"):
        manager.confirm_llm_scenario_draft(draft, confirmed=False)

    monkeypatch.setattr(scenario_manager_module.settings, "data_dir", tmp_path)
    result = manager.confirm_llm_scenario_draft(draft, confirmed=True, provenance={
        "request_text": "生成50颗卫星、2个地面站、1个14GHz同频干扰源，功率42dBm",
        "llm_mode": "online",
        "provider": "openai_compatible",
        "model": "openrouter/free",
        "fallback_used": False,
    })
    assert result["status"] == "ok"
    assert result["confirmation"]["confirmed"] is True
    assert result["confirmation"]["automatic_load"] is False
    assert Path(result["scenario_path"]).exists()
    library_record = next(item for item in manager.list_scenario_library() if item["scenario_id"] == result["scenario_id"])
    assert library_record["origin_label"] == "自然语言场景草案（人工确认）"
    assert library_record["request_text"].startswith("生成50颗卫星")
    assert library_record["llm_review_mode"] == "online_llm"


def test_scenario_library_lists_only_approved_files_and_loads_by_key():
    manager = _manager()
    library = manager.list_scenario_library()
    assert library
    assert all(item["library_key"].startswith(("builtin:", "generated:")) for item in library)
    assert any(item["is_current"] for item in library)
    with pytest.raises(RuntimeError, match="approved scenario library"):
        manager.load_scenario_from_library("generated:../outside.json")

    selected = next(item for item in library if item["library_key"].startswith("builtin:"))
    result = manager.load_scenario_from_library(selected["library_key"])
    assert result["status"] == "ok"
    assert result["library_key"] == selected["library_key"]


def test_frontend_llm_outputs_use_safe_text_nodes():
    dashboard = (Path(__file__).resolve().parents[2] / "frontend" / "static" / "js" / "pages" / "DashboardPage.js").read_text(encoding="utf-8")
    assert "function renderSafePanel" in dashboard
    assert "body.textContent=" in dashboard
    assert "target.replaceChildren()" in dashboard
    assert "agent-workflow-grid" in dashboard
    assert "runSelectedLlmWorkflow" in dashboard
    assert "function responseBasis" in dashboard
    assert "回答依据" in dashboard
    assert "在线 LLM" in dashboard
    assert "离线规则" in dashboard
    assert "确认并加载场景" in dashboard
    assert "confirmScenarioDraft" in dashboard
    assert "openScenarioLibrary" in dashboard
    assert "加载此场景" in dashboard
    assert "生成需求：" in dashboard
    assert "如何理解归因结果（静态示例）" in dashboard
    assert "72.4%" in dashboard
    assert "不是现实世界的绝对因果概率" in dashboard
    assert "function statusLabel" in dashboard
    assert "自动分析当前最高风险链路" in dashboard
    assert not re.search(r"innerHTML\s*=.*\$\{result\.answer", dashboard)
