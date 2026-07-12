"""Deterministic, validation-first natural-language scenario draft compiler."""

from __future__ import annotations

import json
import math
import re
from copy import deepcopy
from datetime import timezone
from typing import Any

from pydantic import ValidationError

from app.models.schemas import ScenarioConfig
from app.services.llm_gateway import LLMGateway


SUPPORTED_NOTE = "MVP 支持卫星数量、轨道面、高度/倾角、地面站、干扰源、频率与功率；复杂战术脚本、时间线和自由地点暂不支持。"
UNSUPPORTED_FEATURES = {
    "复杂战术脚本": ["战术脚本", "策略脚本", "自动对抗", "红蓝对抗", "script"],
    "长期时间线": ["时间线", "长期演化", "按小时", "按天", "timeline"],
    "自由地点/经纬度": ["经纬度", "位于", "部署在", "坐标", "latitude", "longitude"],
}


def _match_number(text: str, patterns: list[str]) -> int | None:
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            return int(match.group(1))
    return None


def _match_float(text: str, patterns: list[str]) -> float | None:
    for pattern in patterns:
        match = re.search(pattern, text, flags=re.IGNORECASE)
        if match:
            return float(match.group(1))
    return None


def _satellite_count(text: str) -> int | None:
    return _match_number(text, [r"(\d+)\s*(?:颗|个)?\s*卫星", r"(\d+)\s*颗?星(?:座)?", r"(\d+)\s*satellites?"])


def _plane_count(text: str) -> int | None:
    return _match_number(text, [r"(\d+)\s*(?:个)?\s*轨道面", r"(?:轨道面|planes?)\s*[:=]?\s*(\d+)", r"(\d+)\s*planes?"])


def _ground_station_count(text: str) -> int | None:
    return _match_number(text, [r"(\d+)\s*(?:个|座)?\s*地面站", r"(\d+)\s*ground\s*stations?"])


def _jammer_count(text: str) -> int | None:
    return _match_number(text, [r"(\d+)\s*(?:个|台)[^，,、。;]{0,30}(?:干扰源|干扰机)", r"(\d+)\s*(?:干扰源|干扰机)", r"(\d+)\s*(?:[^,.;]{0,30}\s)?jammers?"])


def _frequency_hz(text: str) -> float | None:
    value = _match_float(text, [r"(\d+(?:\.\d+)?)\s*ghz"])
    if value is not None:
        return value * 1e9
    lowered = text.lower()
    if re.search(r"\bku\s*(?:band|频段)?\b", lowered):
        return 14e9
    if re.search(r"\bka\s*(?:band|频段)?\b", lowered):
        return 26e9
    return None


def _style(text: str) -> tuple[str, bool]:
    lowered = text.lower()
    mapping = [
        (["扫频", "sweep"], "sweep"),
        (["邻频", "adjacent"], "adjacent_channel"),
        (["宽带", "拦阻", "barrage"], "barrage"),
        (["点频", "窄带", "spot"], "narrowband_spot"),
        (["脉冲", "pulse"], "pulse"),
        (["欺骗", "deceptive"], "deceptive"),
        (["噪声", "noise"], "noise"),
        (["突发", "collision"], "burst_collision"),
        (["同频", "co-channel", "co_channel"], "co_channel"),
    ]
    for tokens, value in mapping:
        if any(token in lowered for token in tokens):
            return value, True
    return "co_channel", False


def _source_type(text: str) -> tuple[str, bool]:
    lowered = text.lower()
    mapping = [
        (["移动", "车载", "ground mobile"], "ground_mobile"),
        (["机载", "空中", "airborne"], "airborne"),
        (["舰载", "海上", "shipborne"], "shipborne"),
        (["星载", "空间非合作", "space_noncoop"], "space_noncoop"),
        (["地面固定", "固定式", "ground fixed"], "ground_fixed"),
    ]
    for tokens, value in mapping:
        if any(token in lowered for token in tokens):
            return value, True
    return "ground_fixed", False


def _exact_walker_layout(total: int, requested_planes: int | None = None) -> tuple[int, int, str | None]:
    total = max(total, 1)
    if requested_planes is not None:
        if 1 <= requested_planes <= 120 and total % requested_planes == 0:
            return requested_planes, total // requested_planes, None
        return 1, total, f"{total} 颗卫星无法按 {requested_planes} 个等规模轨道面精确分配，草案暂采用 1×{total}，请确认轨道面。"
    divisors = [value for value in range(1, min(120, total) + 1) if total % value == 0]
    planes = min(divisors, key=lambda value: abs(value - math.sqrt(total)))
    return planes, total // planes, None


def _ground_stations(count: int) -> list[dict[str, Any]]:
    seeds = [
        ("GS_BEIJING", "Beijing Gateway", 39.9042, 116.4074),
        ("GS_URUMQI", "Urumqi Gateway", 43.8256, 87.6168),
        ("GS_SANYA", "Sanya Gateway", 18.2528, 109.5119),
        ("GS_KASHGAR", "Kashgar Gateway", 39.4704, 75.9898),
        ("GS_SHANGHAI", "Shanghai Gateway", 31.2304, 121.4737),
        ("GS_LHASA", "Lhasa Gateway", 29.6520, 91.1721),
        ("GS_HARBIN", "Harbin Gateway", 45.8038, 126.5349),
        ("GS_KUNMING", "Kunming Gateway", 25.0389, 102.7183),
    ]
    return [
        {"id": sid, "name": name, "latitude": lat, "longitude": lon, "altitude_m": 50, "antenna_gain_dbi": 35, "visible_elevation_deg": 5}
        for sid, name, lat, lon in seeds[: max(0, min(count, len(seeds)))]
    ]


def _jammers(count: int, freq: float, power: float, style: str, source_type: str) -> list[dict[str, Any]]:
    seeds = [(35.0, 108.0), (39.5, 116.2), (31.2, 121.1), (22.5, 113.9), (43.7, 87.5)]
    return [
        {
            "id": f"nl_jam_{idx + 1}",
            "name": f"NL generated jammer {idx + 1}",
            "source_type": source_type,
            "jamming_style": style,
            "latitude": seeds[idx][0],
            "longitude": seeds[idx][1],
            "altitude_m": 0,
            "tx_power_dbm": power,
            "center_freq_hz": freq,
            "bandwidth_hz": 80e6 if style in {"co_channel", "narrowband_spot"} else 200e6,
            "antenna_gain_dbi": 12,
        }
        for idx in range(max(0, min(count, len(seeds))))
    ]


def compile_rule_based_draft(prompt: str, base: ScenarioConfig) -> tuple[dict[str, Any], dict[str, Any]]:
    text = (prompt or "").strip()
    base_constellation = base.constellation or {}
    base_satellites = int(base_constellation.get("planes", 1)) * int(base_constellation.get("sats_per_plane", 50))
    requested_satellites = _satellite_count(text)
    requested_planes = _plane_count(text)
    station_count = _ground_station_count(text)
    jammer_count = _jammer_count(text)
    altitude = _match_float(text, [r"(?:高度|altitude)\s*[:=]?\s*(\d+(?:\.\d+)?)", r"(\d+(?:\.\d+)?)\s*(?:km|公里)\s*(?:高度|轨道)"])
    inclination = _match_float(text, [r"(?:倾角|inclination)\s*[:=]?\s*(\d+(?:\.\d+)?)", r"(\d+(?:\.\d+)?)\s*(?:度|°)\s*(?:倾角)?"])
    frequency = _frequency_hz(text)
    power = _match_float(text, [r"(?:功率|power)\s*[:=]?\s*(\d+(?:\.\d+)?)", r"(\d+(?:\.\d+)?)\s*dbm"])
    style, style_explicit = _style(text)
    source_type, source_explicit = _source_type(text)

    satellites = requested_satellites if requested_satellites is not None else max(base_satellites, 1)
    planes, sats_per_plane, layout_confirmation = _exact_walker_layout(satellites, requested_planes)
    stations = station_count if station_count is not None else max(1, len(base.ground_stations))
    jammers = jammer_count if jammer_count is not None else max(1, len(base.jammers))
    altitude = altitude if altitude is not None else float(base_constellation.get("altitude_km", 550.0))
    inclination = inclination if inclination is not None else float(base_constellation.get("inclination_deg", 53.0))
    frequency = frequency if frequency is not None else float(base.default_links.get("sgl_center_freq_hz", 14e9))
    power = power if power is not None else 42.0

    explicit = {
        "satellite_count": requested_satellites is not None,
        "planes": requested_planes is not None,
        "altitude_km": _match_float(text, [r"(?:高度|altitude)\s*[:=]?\s*(\d+(?:\.\d+)?)", r"(\d+(?:\.\d+)?)\s*(?:km|公里)\s*(?:高度|轨道)"]) is not None,
        "inclination_deg": _match_float(text, [r"(?:倾角|inclination)\s*[:=]?\s*(\d+(?:\.\d+)?)", r"(\d+(?:\.\d+)?)\s*(?:度|°)\s*(?:倾角)?"]) is not None,
        "ground_station_count": station_count is not None,
        "jammer_count": jammer_count is not None,
        "frequency_hz": _frequency_hz(text) is not None,
        "jammer_power_dbm": _match_float(text, [r"(?:功率|power)\s*[:=]?\s*(\d+(?:\.\d+)?)", r"(\d+(?:\.\d+)?)\s*dbm"]) is not None,
        "jamming_style": style_explicit,
        "jammer_source_type": source_explicit,
    }
    defaults = [key for key, provided in explicit.items() if not provided]
    unsupported = [label for label, tokens in UNSUPPORTED_FEATURES.items() if any(token in text.lower() for token in tokens)]
    issues: list[dict[str, str]] = []
    if not text:
        issues.append({"level": "error", "path": "prompt", "message": "场景描述不能为空。"})
    if satellites < 1 or satellites > 3000:
        issues.append({"level": "error", "path": "prompt.satellite_count", "message": "卫星数量必须在 1-3000 之间。"})
    if requested_planes is not None and not 1 <= requested_planes <= 120:
        issues.append({"level": "error", "path": "prompt.planes", "message": "轨道面必须在 1-120 之间。"})
    if stations < 0 or stations > 8:
        issues.append({"level": "error", "path": "prompt.ground_station_count", "message": "地面站数量必须在 0-8 之间。"})
    if jammers < 0 or jammers > 5:
        issues.append({"level": "error", "path": "prompt.jammer_count", "message": "干扰源数量必须在 0-5 之间。"})
    if unsupported:
        issues.append({"level": "error", "path": "prompt", "message": f"暂不支持：{'、'.join(unsupported)}。"})

    confirmations = ["草案校验通过后仍需用户确认，系统不会自动加载。"]
    if layout_confirmation:
        confirmations.append(layout_confirmation)
    if defaults:
        confirmations.append(f"以下字段采用当前场景或安全默认值：{', '.join(defaults)}。")

    draft = base.model_dump(mode="json")
    draft["scenario_id"] = "nl2scene_draft"
    draft["name"] = "NL2Scene Draft"
    draft["constellation"] = {"type": "walker", "planes": planes, "sats_per_plane": sats_per_plane, "altitude_km": altitude, "inclination_deg": inclination}
    draft["ground_stations"] = _ground_stations(stations)
    draft["jammers"] = _jammers(jammers, frequency, power, style, source_type)
    draft["default_links"] = {**draft.get("default_links", {}), "sgl_center_freq_hz": frequency, "isl_center_freq_hz": 26e9 if frequency < 20e9 else frequency}
    if hasattr(base.epoch, "isoformat"):
        draft["epoch"] = base.epoch.astimezone(timezone.utc).isoformat() if base.epoch.tzinfo else base.epoch.isoformat()
    metadata = {
        "status": "unsupported" if unsupported else ("invalid" if issues else "compiled"),
        "supported": not unsupported,
        "requested_satellite_count": requested_satellites,
        "explicit_fields": [key for key, provided in explicit.items() if provided],
        "defaulted_fields": defaults,
        "unsupported_features": unsupported,
        "issues": issues,
        "pending_confirmations": confirmations,
        "base_scenario": {"scenario_id": base.scenario_id, "name": base.name},
        "request_text": text[:500],
    }
    return draft, metadata


def build_rule_based_draft(prompt: str, base: ScenarioConfig) -> dict[str, Any]:
    return compile_rule_based_draft(prompt, base)[0]


def validate_scenario_draft(draft: dict[str, Any]) -> dict[str, Any]:
    issues: list[dict[str, Any]] = []
    try:
        scenario = ScenarioConfig(**draft)
    except ValidationError as exc:
        return {
            "status": "invalid",
            "valid": False,
            "ready_for_confirmation": False,
            "issues": [{"level": "error", "path": ".".join(str(part) for part in err.get("loc", [])), "message": err.get("msg", "invalid")} for err in exc.errors()],
            "defaulted_fields": [],
            "pending_confirmations": [],
            "guardrails": LLMGateway.guardrails({"draft_only": True}),
        }
    constellation = scenario.constellation or {}
    if constellation.get("type") != "walker":
        issues.append({"level": "error", "path": "constellation.type", "message": "NL2Scene MVP 仅允许 walker 星座草案。"})
    planes = int(constellation.get("planes", 0))
    sats_per_plane = int(constellation.get("sats_per_plane", 0))
    total = planes * sats_per_plane
    if total <= 0 or total > 3000:
        issues.append({"level": "error", "path": "constellation", "message": "卫星数量必须在 1-3000 之间。"})
    if planes <= 0 or planes > 120:
        issues.append({"level": "error", "path": "constellation.planes", "message": "轨道面必须在 1-120 之间。"})
    altitude = float(constellation.get("altitude_km", 0.0))
    inclination = float(constellation.get("inclination_deg", -1.0))
    if not 160 <= altitude <= 2000:
        issues.append({"level": "error", "path": "constellation.altitude_km", "message": "轨道高度必须在 160-2000 km 之间。"})
    if not 0 <= inclination <= 180:
        issues.append({"level": "error", "path": "constellation.inclination_deg", "message": "轨道倾角必须在 0-180 度之间。"})
    if len(scenario.ground_stations) > 8:
        issues.append({"level": "error", "path": "ground_stations", "message": "地面站数量不能超过 8。"})
    if len(scenario.jammers) > 5:
        issues.append({"level": "error", "path": "jammers", "message": "干扰源数量不能超过 5。"})
    for key in ["sgl_center_freq_hz", "isl_center_freq_hz"]:
        freq = float(scenario.default_links.get(key, 0.0))
        if freq and not 12e9 <= freq <= 28e9:
            issues.append({"level": "error", "path": f"default_links.{key}", "message": "频率必须位于 12-28 GHz。"})
    for idx, jammer in enumerate(scenario.jammers):
        if not 0 <= jammer.tx_power_dbm <= 80:
            issues.append({"level": "error", "path": f"jammers.{idx}.tx_power_dbm", "message": "干扰源功率必须位于 0-80 dBm。"})
        if not 12e9 <= jammer.center_freq_hz <= 28e9:
            issues.append({"level": "error", "path": f"jammers.{idx}.center_freq_hz", "message": "干扰源频率必须位于 12-28 GHz。"})
    valid = not any(item["level"] == "error" for item in issues)
    return {
        "status": "valid" if valid else "invalid",
        "valid": valid,
        "ready_for_confirmation": valid,
        "scenario_id": scenario.scenario_id,
        "satellite_count": total,
        "ground_station_count": len(scenario.ground_stations),
        "jammer_count": len(scenario.jammers),
        "issues": issues,
        "defaulted_fields": [],
        "pending_confirmations": ["草案不会自动加载；加载前必须由用户确认。"] if valid else [],
        "guardrails": LLMGateway.guardrails({"draft_only": True, "requires_user_confirmation_before_load": True}),
    }


class NL2SceneService:
    def draft(self, prompt: str, base: ScenarioConfig, allow_online_llm: bool = True) -> dict[str, Any]:
        rule_draft, compilation = compile_rule_based_draft(prompt, base)
        validation = validate_scenario_draft(rule_draft)
        validation["issues"] = compilation["issues"] + validation["issues"]
        validation["defaulted_fields"] = compilation["defaulted_fields"]
        validation["pending_confirmations"] = compilation["pending_confirmations"]
        validation["valid"] = validation["valid"] and not any(item["level"] == "error" for item in compilation["issues"])
        validation["ready_for_confirmation"] = validation["valid"] and compilation["supported"]
        validation["status"] = "valid" if validation["ready_for_confirmation"] else compilation["status"]
        answer = f"已生成受控场景草案：{validation.get('satellite_count', 0)} 星、{validation.get('ground_station_count', 0)} 个地面站、{validation.get('jammer_count', 0)} 个干扰源。{SUPPORTED_NOTE}"
        gateway = LLMGateway()
        common = {
            "evidence": [{"type": "scenario_draft", "validation": validation, "base_scenario": compilation["base_scenario"]}],
            "recommendations": [SUPPORTED_NOTE, *compilation["pending_confirmations"]],
            "guardrails": {"draft_only": True, "requires_user_confirmation_before_load": True, "automatic_load_available": False},
            "feature_name": "nl2scene_review",
            "draft": rule_draft,
            "compilation": compilation,
            "validation": validation,
        }
        if allow_online_llm and validation["ready_for_confirmation"]:
            return gateway.chat(
                [
                    {"role": "system", "content": "你是 NL2Scene 草案审阅器。只能基于给定校验结果指出缺失项，不得生成配置、声称已加载场景或建议自动执行。"},
                    {"role": "user", "content": f"自然语言：{prompt}\n校验：{json.dumps(validation, ensure_ascii=False)}\n草案摘要：{json.dumps(rule_draft, ensure_ascii=False)[:5000]}"},
                ],
                fallback_answer=answer,
                **common,
            )
        return gateway.fallback_response(answer, **common)

    def validate(self, draft: dict[str, Any]) -> dict[str, Any]:
        return validate_scenario_draft(deepcopy(draft))


nl2scene_service = NL2SceneService()
