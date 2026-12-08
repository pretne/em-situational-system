"""Model-assisted scene configuration and bounded simulation feedback."""

import json
import math
from collections.abc import Callable
from time import perf_counter

from pydantic import ValidationError

from app.models.coexistence import CoexistenceDraftRequest, CoexistenceScenario, StudyCase, parameter_matches, scenario_parameter
from app.services.coexistence import emission_segments, overlap_mhz, run_study
from app.services.llm_gateway import LLMGateway


Generator = Callable[[str, str], dict]
MAX_ATTEMPTS = 3
TEMPERATURE = 0
MAX_OUTPUT_TOKENS = 2500
INSTRUCTIONS = (
    "将中文民用卫星共存仿真需求转换成一个 JSON 对象。频率及带宽统一用 MHz，功率用 dBm。"
    "lower 的范围为 11700–12150 MHz，upper 为 12150–12700 MHz，信道必须完整落在其频段内。"
    "发射谱由主信道和两侧肩部构成。reference 中 other 为 null；co_channel 要求主信道重叠；"
    "adjacent 要求同一频段内主信道不相交但肩部进入接收通带；out_of_band 要求这两条信道属于不同频段，"
    "且肩部进入接收通带。fixed_parameters 是用户确认的字段路径及数值。明确指定的用户参数必须保留，"
    "修订时只调整反馈涉及且用户未明确指定的字段。必需参数矛盾且无法满足时，"
    "可返回 {\"status\":\"needs_clarification\",\"reason\":\"需要澄清的问题\"}。只输出 JSON。配置结构："
    + json.dumps(CoexistenceScenario.model_json_schema(), ensure_ascii=False)
)


def generate_study_config(instructions: str, task: str) -> dict:
    return LLMGateway().chat(
        [{"role": "system", "content": instructions}, {"role": "user", "content": task}],
        temperature=TEMPERATURE, max_tokens=MAX_OUTPUT_TOKENS, feature_name="civil_coexistence_scene",
    )


def _reject_nonfinite(token: str):
    raise ValueError(f"Non-finite JSON number: {token}")


def _finite_float(token: str) -> float:
    value = float(token)
    if not math.isfinite(value):
        _reject_nonfinite(token)
    return value


def _parse_output(answer: str):
    text = answer.strip()
    lines = text.splitlines()
    if len(lines) >= 3 and lines[0].lower() in {"```json", "```"} and lines[-1] == "```":
        text = "\n".join(lines[1:-1])
    return json.loads(text, parse_constant=_reject_nonfinite, parse_float=_finite_float)


def _configuration_case(scenario: CoexistenceScenario) -> str:
    other = scenario.other
    if other is None:
        return "reference"
    passband = scenario.desired.channel.interval_mhz
    if overlap_mhz(passband, other.channel.interval_mhz):
        return "co_channel"
    if not any(overlap_mhz(passband, (row.low_mhz, row.high_mhz)) for row in emission_segments(other)):
        return "no_coupling"
    return "adjacent" if other.channel.band == scenario.desired.channel.band else "out_of_band"


def fixed_parameter_issues(draft: dict, fixed: dict) -> list[dict]:
    issues = []
    for path, expected in fixed.items():
        try:
            actual = scenario_parameter(draft, path)
        except KeyError:
            actual = "（缺失）"
        if not parameter_matches(expected, actual):
            issues.append({"field": path, "code": "fixed_parameter_changed", "expected": expected, "actual": actual,
                           "message": f"用户已确认 {path} 为 {json.dumps(expected, ensure_ascii=False)}。请保留该参数。"})
    return issues


def assess_run(scenario: CoexistenceScenario, study: dict, expected_case: StudyCase) -> list[dict]:
    samples = study["samples"]
    if not any(row["signal_visible"] for row in samples):
        return [{"field": "receiver_latitude_deg/receiver_longitude_deg", "code": "desired_not_visible",
                 "message": "试跑窗口内看不到系统 A。合成场景的赤道原点接收站可作为视线检查的参考。若用户指定站址，保留该要求。"}]
    actual = _configuration_case(scenario)
    if actual != expected_case:
        return [{"field": "other.channel/other.shoulder_width_mhz", "code": "case_mismatch",
                 "message": f"要求工况为 {expected_case}，配置对应 {actual}。"}]
    if expected_case != "reference" and not any(row["contributions"] for row in samples):
        return [{"field": "receiver_latitude_deg/receiver_longitude_deg/steps", "code": "no_received_coupling",
                 "message": "试跑未采到两系统同时可见且发生通带耦合的样本。"}]
    return []


def study_task(request: CoexistenceDraftRequest) -> dict:
    return {"request": request.prompt, "expected_case": request.expected_case, "fixed_parameters": request.fixed_parameters}


def configure_study(
    request: CoexistenceDraftRequest, generate: Generator = generate_study_config, *, initial: tuple[dict, float] | None = None,
) -> dict:
    started = perf_counter()
    attempts = []
    last_draft = None
    simulation = None
    final_issues = []
    max_attempts = MAX_ATTEMPTS if request.method == "llm_feedback" else 1
    for index in range(max_attempts):
        task = study_task(request)
        if attempts:
            task["previous_draft"] = last_draft
            task["feedback"] = final_issues
        if index == 0 and initial is not None:
            reply, generation_sec = initial
        else:
            stage_start = perf_counter()
            reply = generate(INSTRUCTIONS, json.dumps(task, ensure_ascii=False))
            generation_sec = perf_counter() - stage_start
        attempt = {"generation_sec": generation_sec, "validation_sec": 0.0, "simulation_sec": 0.0,
                   "model": reply.get("model"), "mode": reply.get("mode"), "provider": reply.get("provider"),
                   "request_id": reply.get("request_id"), "system_fingerprint": reply.get("system_fingerprint"),
                   "token_usage": reply.get("token_usage"), "draft": None, "issues": [], "case_met": False,
                   "schema_valid": False, "executed": False}
        attempts.append(attempt)
        simulation = None
        last_draft = None
        if reply.get("fallback_used") or reply.get("mode") not in {"online", "simulated"}:
            attempt["issues"] = [{"field": "model", "code": reply.get("error_type") or "model_unavailable",
                                  "message": "未收到可用于本组实验的在线模型输出。"}]
            if reply.get("provider_error_code"):
                attempt["issues"][0]["provider_code"] = reply["provider_error_code"]
            break

        stage_start = perf_counter()
        try:
            last_draft = _parse_output(reply["answer"])
            if isinstance(last_draft, dict) and last_draft.get("status") == "needs_clarification":
                reason = last_draft.get("reason")
                attempt["issues"] = [{"field": "request", "code": "needs_clarification",
                                      "message": reason[:400] if isinstance(reason, str) else "请澄清需求。"}]
                attempt["validation_sec"] = perf_counter() - stage_start
                break
            attempt["draft"] = last_draft
            scenario = CoexistenceScenario.model_validate(last_draft)
        except ValidationError as exc:
            final_issues = [{"field": ".".join(map(str, issue["loc"])) or "draft", "code": issue["type"],
                             "message": issue["msg"]} for issue in exc.errors(include_input=False)]
        except (AttributeError, KeyError, TypeError, ValueError):
            final_issues = [{"field": "draft", "code": "invalid_json", "message": "请返回符合结构的 JSON 对象。"}]
        else:
            attempt["schema_valid"] = True
            actual = _configuration_case(scenario)
            final_issues = []
            if request.method != "llm_direct":
                final_issues = fixed_parameter_issues(last_draft, request.fixed_parameters)
                if actual != request.expected_case:
                    final_issues.append({"field": "other.channel/other.shoulder_width_mhz", "code": "case_mismatch",
                                         "message": f"要求工况为 {request.expected_case}，配置对应 {actual}。"})
        attempt["validation_sec"] = perf_counter() - stage_start
        if not final_issues:
            stage_start = perf_counter()
            simulation = run_study(scenario)
            attempt["simulation_sec"] = perf_counter() - stage_start
            attempt["executed"] = True
            final_issues = assess_run(scenario, simulation, request.expected_case)
            if request.method == "llm_direct":
                final_issues.extend(fixed_parameter_issues(last_draft, request.fixed_parameters))
            attempt["case_met"] = not final_issues
        attempt["issues"] = final_issues
        if not final_issues:
            break

    final = attempts[-1]
    return {"method": request.method, "expected_case": request.expected_case, "attempts": attempts,
            "fixed_parameters": request.fixed_parameters,
            "ready": final["case_met"], "draft": final["draft"], "simulation": simulation,
            "elapsed_sec": perf_counter() - started + (initial[1] if initial is not None else 0.0)}
