"""面向证据链态势解释的离线优先 AI Agent。"""

from __future__ import annotations

import json
import os
from typing import Any

import httpx

from app.models.schemas import SituationalSnapshot
from app.services.knowledge import load_rules


RISK_LABELS = {"normal": "正常", "mild": "轻微", "moderate": "中等", "severe": "严重", "unavailable": "不可用"}


def _risk_label(level: str) -> str:
    return RISK_LABELS.get(str(level), str(level))


AGENT_REFERENCES = {
    "OpenAI-compatible Chat Completions": {
        "note": "后端可调用任何提供 /chat/completions 的 OpenAI-compatible 服务；API 密钥只保存在服务端。",
        "env": ["LLM_PROVIDER", "LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL"],
    },
    "Local Rules": {
        "note": "未配置密钥时，Agent 使用确定性的 ITU/快照规则兜底，并仍然返回证据链。",
    },
}

SYSTEM_PROMPT = """你是电磁干扰态势数字孪生系统的工程解释 Agent。
请用中文回答，必须结合当前快照、工具上下文和知识规则中的具体数值。
回答必须区分：1) 模型计算事实；2) 规则/知识推断；3) 大模型建议。
不要编造不存在的链路、频段、干扰源或预测窗口；如果上下文不足，请明确说明。"""


def _agent_config() -> dict[str, Any]:
    provider = os.getenv("LLM_PROVIDER", "offline").strip().lower()
    return {
        "provider": provider,
        "api_key": os.getenv("LLM_API_KEY", "").strip(),
        "base_url": os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").strip().rstrip("/"),
        "model": os.getenv("LLM_MODEL", "gpt-4o-mini").strip(),
        "timeout_s": max(5.0, min(60.0, float(os.getenv("LLM_TIMEOUT_S", "20")))),
    }


def agent_status() -> dict[str, Any]:
    config = _agent_config()
    has_key = bool(config["api_key"])
    online = has_key and config["provider"] in {"openai", "openai_compatible", "openrouter", "groq", "custom"}
    return {
        "mode": "online" if online else "offline",
        "provider": config["provider"] if online else "local-rules",
        "model": config["model"] if online else "local-rules",
        "has_api_key": has_key,
        "capabilities": [
            "基于证据链的风险解释",
            "工具编排的预测、冲突和报告摘要",
            "面向本地规则库的 RAG 检索",
            "不直接控制设备的决策支撑建议",
            "配置后支持 OpenAI-compatible 在线模型",
        ],
        "env_keys": ["LLM_PROVIDER", "LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL", "LLM_TIMEOUT_S"],
        "security_note": "LLM_API_KEY 仅由后端读取，不会返回给前端。",
    }


def _question_intents(question: str) -> set[str]:
    text = (question or "").lower()
    intents: set[str] = {"snapshot"}
    if any(token in text for token in ["预测", "趋势", "forecast", "future", "未来", "30", "60", "300", "600"]):
        intents.add("forecast")
    if any(token in text for token in ["频", "冲突", "spectrum", "conflict", "资源"]):
        intents.add("spectrum")
    if any(token in text for token in ["报告", "总结", "实验", "report", "summary", "导出"]):
        intents.add("report")
    if any(token in text for token in ["下游", "告警", "payload", "alert", "处置", "建议"]):
        intents.add("downstream")
    if any(token in text for token in ["规则", "itu", "传播", "雨衰", "模型", "标准", "知识"]):
        intents.add("knowledge")
    if any(token in text for token in ["风险", "risk", "降级", "为什么", "原因"]):
        intents.add("risk")
    return intents


def _risk_rule(sinr_db: float) -> str:
    if sinr_db < 0:
        return "SINR<0dB：不可用"
    if sinr_db < 5:
        return "0<=SINR<5dB：严重"
    if sinr_db < 10:
        return "5<=SINR<10dB：中等"
    if sinr_db < 15:
        return "10<=SINR<15dB：轻微"
    return "SINR>=15dB：正常"


def _snapshot_evidence(snapshot: SituationalSnapshot | None) -> tuple[list[dict[str, Any]], list[str]]:
    if not snapshot:
        return [], []
    visible = [link for link in snapshot.links if link.visible]
    worst = sorted(visible, key=lambda link: (link.sinr_db, -len(link.active_jammers)))[:5]
    risk_explanations = {
        item.get("link_id"): item
        for item in (snapshot.spectrum_resources or {}).get("risk_explanations", [])
        if item.get("link_id")
    }
    evidence = []
    for link in worst:
        explanation = risk_explanations.get(link.link_id, {})
        evidence.append({
            "type": "link_fact",
            "link_id": link.link_id,
            "link_type": link.link_type.value,
            "source_id": link.source_id,
            "target_id": link.target_id,
            "risk_level": link.risk_level.value,
            "risk_level_label": _risk_label(link.risk_level.value),
            "sinr_db": round(link.sinr_db, 2),
            "snr_db": round(link.snr_db, 2),
            "inr_db": round(link.inr_db, 2),
            "risk_rule": _risk_rule(link.sinr_db),
            "ber": link.ber,
            "capacity_mbps": round(link.capacity_mbps, 3),
            "availability_percent": link.availability.get("percent"),
            "availability_state": link.availability.get("state"),
            "center_freq_hz": link.center_freq_hz,
            "center_freq_ghz": round(link.center_freq_hz / 1e9, 4) if link.center_freq_hz else None,
            "interference_power_dbm": round(link.interference_power_dbm, 2),
            "active_jammers": [item.get("id") for item in link.active_jammers if item.get("id")],
            "reason_tags": explanation.get("reasons", []),
            "conflict_count": len(explanation.get("conflicts", [])),
        })
    recommendations = []
    if worst:
        first = worst[0]
        recommendations.append(f"候选处置：优先检查链路 {first.link_id}，当前 SINR={first.sinr_db:.1f} dB，风险等级为 {_risk_label(first.risk_level.value)}。")
        if first.center_freq_hz:
            recommendations.append(f"候选处置：以 {first.center_freq_hz/1e9:.2f} GHz 为基准评估约 200 MHz 频偏，不直接自动改频。")
        if first.active_jammers:
            recommendations.append(f"候选处置：核查主导干扰源 {', '.join(item.get('id', '') for item in first.active_jammers[:3])} 的时频覆盖。")
    conflicts = (snapshot.spectrum_resources or {}).get("conflict_bins", [])[:3]
    for item in conflicts:
        recommendations.append(f"候选处置：关注频段 {item.get('freq_range_ghz') or item.get('freq_range_hz')}，冲突风险 {item.get('risk_score')}。")
    return evidence, recommendations[:8]


def _knowledge_records(question: str, limit: int = 6) -> list[dict[str, Any]]:
    intents = _question_intents(question)
    rules = load_rules()
    records: list[dict[str, Any]] = []
    for category in ["standards", "physics", "spectrum", "propagation", "decision_support", "experience"]:
        for item in rules.get(category, []):
            text = json.dumps(item, ensure_ascii=False).lower()
            score = 0
            if "knowledge" in intents or "risk" in intents:
                score += 1
            if "spectrum" in intents and any(token in text for token in ["freq", "频", "spectrum", "冲突", "band"]):
                score += 3
            if "forecast" in intents and any(token in text for token in ["预测", "forecast", "窗口", "horizon"]):
                score += 3
            if any(token in text for token in ["sinr", "itu", "p.525", "p.618", "p.676", "p.838"]):
                score += 2
            if score > 0:
                records.append({"category": category, "score": score, **item})
    records.sort(key=lambda item: item.get("score", 0), reverse=True)
    return [{k: v for k, v in item.items() if k != "score"} for item in records[:limit]]


def _tool_evidence(tool_context: dict[str, Any] | None, intents: set[str]) -> list[dict[str, Any]]:
    if not tool_context:
        return []
    evidence: list[dict[str, Any]] = []
    if "risk" in intents and tool_context.get("risk_assessment"):
        evidence.append({"type": "risk_assessment", "value": tool_context["risk_assessment"]})
    if "forecast" in intents and tool_context.get("forecast"):
        forecast = tool_context["forecast"]
        evidence.append({
            "type": "forecast",
            "method": forecast.get("method"),
            "prediction_confidence": forecast.get("prediction_confidence"),
            "future_high_risk_links": forecast.get("future_high_risk_links", [])[:5],
            "risk_evolution": forecast.get("link_risk_evolution", [])[:4],
            "windows_s": [item.get("horizon_sec") for item in forecast.get("multi_scale", [])],
        })
    if "spectrum" in intents and tool_context.get("spectrum_conflicts"):
        conflicts = tool_context["spectrum_conflicts"]
        evidence.append({"type": "spectrum_conflicts", "count": conflicts.get("count", 0), "top_conflicts": conflicts.get("conflicts", [])[:5]})
    if "report" in intents and tool_context.get("report"):
        report = tool_context["report"]
        evidence.append({
            "type": "report_summary",
            "scenario_id": report.get("scenario_id"),
            "summary": report.get("summary", {}),
            "affected_links": report.get("affected_links", [])[:5],
            "spectrum_conflict_summary": report.get("spectrum_conflict_summary", {}),
            "feedback_samples": report.get("feedback_summary", {}).get("count", 0),
        })
    if "downstream" in intents and tool_context.get("downstream_payload"):
        payload = tool_context["downstream_payload"]
        evidence.append({
            "type": "downstream_payload",
            "link_assessments": payload.get("link_assessments", [])[:5],
            "alerts": payload.get("alerts", [])[:5],
            "spectrum_summary": payload.get("spectrum_summary", {}),
        })
    if tool_context.get("cognitive_explain"):
        item = tool_context["cognitive_explain"]
        evidence.append({"type": "cognitive_explain", "target": item.get("target", {}), "evidence_chain": item.get("evidence_chain", [])[:4], "guardrails": item.get("guardrails", {})})
    if tool_context.get("cognitive_what_if"):
        item = tool_context["cognitive_what_if"]
        evidence.append({"type": "cognitive_what_if", "hypothesis": item.get("hypothesis", {}), "counterfactual": item.get("counterfactual", {}), "recommendations": item.get("recommendations", [])[:3]})
    if tool_context.get("cognitive_recommend"):
        item = tool_context["cognitive_recommend"]
        evidence.append({"type": "cognitive_recommend", "recommendations": item.get("recommendations", [])[:5], "guardrails": item.get("guardrails", {})})
    return evidence


def _compact_json(data: Any, limit: int = 5000) -> str:
    text = json.dumps(data, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[:limit] + "...[truncated]"


def _compact_context(
    snapshot: SituationalSnapshot | None,
    evidence: list[dict[str, Any]],
    tool_evidence: list[dict[str, Any]],
    knowledge: list[dict[str, Any]],
) -> str:
    if not snapshot:
        return "当前没有态势快照。"
    summary = (snapshot.spectrum_resources or {}).get("summary", {})
    heat = (snapshot.situation_heatmap or {}).get("summary", {})
    kpi = snapshot.kpi or {}
    lines = [
        f"时间: {snapshot.timestamp.isoformat()}",
        f"场景: {snapshot.scenario_id}",
        f"卫星总数: {kpi.get('satellite_total')}; 链路总数: {kpi.get('link_total')}; 可见链路: {kpi.get('visible_links')}",
        f"严重风险链路: {kpi.get('severe_risk_links')}; 平均 SINR: {kpi.get('average_sinr_db')} dB",
        f"频谱分配: {summary.get('allocation_count')}; 冲突: {summary.get('conflict_count')}; 高风险冲突: {summary.get('high_risk_conflict_count')}",
        f"热力热点: {heat.get('hotspot_count')}; 最高区域风险: {heat.get('max_risk')}",
    ]
    for item in evidence[:5]:
        lines.append(
            "证据链路: "
            f"{item['link_id']} 风险={item.get('risk_level_label', item['risk_level'])} SINR={item['sinr_db']}dB "
            f"INR={item['inr_db']}dB BER={item['ber']} capacity={item['capacity_mbps']}Mbps "
            f"rule={item['risk_rule']} jammers={item['active_jammers']} reasons={item['reason_tags']}"
        )
    if tool_evidence:
        lines.append("工具上下文: " + _compact_json(tool_evidence, limit=3500))
    if knowledge:
        lines.append("知识规则: " + _compact_json(knowledge, limit=2500))
    return "\n".join(lines)


def _format_offline_answer(
    question: str,
    snapshot: SituationalSnapshot | None,
    evidence: list[dict[str, Any]],
    tool_evidence: list[dict[str, Any]],
    knowledge: list[dict[str, Any]],
) -> str:
    q = (question or "").lower()
    facts: list[str] = []
    inference: list[str] = []
    advice: list[str] = []
    if evidence:
        top = evidence[0]
        jammer_text = ", ".join(top.get("active_jammers") or []) or "未识别到显著活动干扰源"
        facts.append(
            f"最高风险链路 {top['link_id']} 的 SINR={top['sinr_db']} dB、INR={top['inr_db']} dB、"
            f"BER={top['ber']}、容量={top['capacity_mbps']} Mbps，风险等级为 {top.get('risk_level_label', top['risk_level'])}。"
        )
        inference.append(f"按阈值规则 {top['risk_rule']} 判断，并结合活动干扰源 {jammer_text}、原因标签 {top.get('reason_tags') or []}。")
        advice.append(f"先复核 {top['link_id']} 的链路预算、干扰源覆盖和 {top.get('center_freq_ghz')} GHz 附近频谱占用。")
    elif snapshot:
        facts.append(f"当前场景 {snapshot.scenario_id} 有 {snapshot.kpi.get('visible_links', 0)} 条可见链路。")
    else:
        facts.append("当前没有可用态势快照。")

    for item in tool_evidence:
        if item["type"] == "forecast":
            windows = ", ".join(str(i) for i in item.get("windows_s", []) if i)
            high = item.get("future_high_risk_links", [])
            facts.append(f"预测工具已评估窗口 {windows} 秒，置信度统计为 {item.get('prediction_confidence')}。")
            if high:
                inference.append(f"未来高风险候选首位为 {high[0].get('link_id')}，预测 SINR={high[0].get('predicted_sinr_db')} dB。")
        if item["type"] == "spectrum_conflicts":
            facts.append(f"频谱冲突工具检测到 {item.get('count', 0)} 个冲突项。")
            top_conflicts = item.get("top_conflicts") or []
            if top_conflicts:
                inference.append(f"最高冲突风险约为 {top_conflicts[0].get('risk_score')}，类型 {top_conflicts[0].get('conflict_type') or top_conflicts[0].get('kind')}。")
        if item["type"] == "report_summary":
            facts.append(f"报告摘要覆盖 {len(item.get('affected_links', []))} 条重点受影响链路，反馈样本数 {item.get('feedback_samples', 0)}。")
        if item["type"] == "downstream_payload":
            facts.append(f"下游 payload 当前包含 {len(item.get('link_assessments', []))} 条链路评估和 {len(item.get('alerts', []))} 条告警样例。")
            advice.append("将下游动作保持为人工确认或外部控制模块消费，本 Agent 只给候选建议。")

    if "itu" in q or "传播" in question or "雨衰" in question or "模型" in question:
        inference.append("传播解释应优先参考 ITU-R P.525/P.676/P.618/P.838 和系统物理一致性校验，不由大模型直接重算链路预算。")
    if "预测" in question or "趋势" in question:
        advice.append("用多窗口预测看趋势方向，实际告警仍以 PredictionEngine 和 RiskEngine 的结构化结果为准。")
    if "频" in question or "冲突" in question:
        advice.append("优先查看冲突排序和相邻频段可用性，再把频率偏移作为候选处置方案。")
    if knowledge:
        inference.append("已检索本地知识规则：" + ", ".join(str(item.get("id") or item.get("source")) for item in knowledge[:4]))

    return "\n".join([
        "模型计算事实：" + ("；".join(facts) if facts else "暂无。"),
        "规则/知识推断：" + ("；".join(inference) if inference else "暂无足够规则证据。"),
        "大模型建议：" + ("；".join(advice) if advice else "建议先获取当前态势快照并复核关键链路。"),
    ])


def _online_answer(
    question: str,
    snapshot: SituationalSnapshot | None,
    history: list[dict[str, Any]],
    evidence: list[dict[str, Any]],
    recommendations: list[str],
    tool_evidence: list[dict[str, Any]],
    knowledge: list[dict[str, Any]],
) -> dict[str, Any]:
    config = _agent_config()
    context = _compact_context(snapshot, evidence, tool_evidence, knowledge)
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "system", "content": f"当前态势、工具和知识上下文：\n{context}"},
    ]
    for item in (history or [])[-8:]:
        role = item.get("role")
        content = str(item.get("content", ""))[:2000]
        if role in {"user", "assistant"} and content:
            messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": question})
    payload = {"model": config["model"], "messages": messages, "temperature": 0.2, "max_tokens": 1100}
    headers = {"Authorization": f"Bearer {config['api_key']}", "Content-Type": "application/json"}
    with httpx.Client(timeout=config["timeout_s"]) as client:
        response = client.post(f"{config['base_url']}/chat/completions", json=payload, headers=headers)
        response.raise_for_status()
        data = response.json()
    answer = data.get("choices", [{}])[0].get("message", {}).get("content", "").strip()
    if not answer:
        raise RuntimeError("LLM response did not contain message content")
    return {
        "mode": "online",
        "provider": config["provider"],
        "model": config["model"],
        "answer": answer,
        "evidence": evidence + tool_evidence,
        "recommendations": recommendations,
        "knowledge": knowledge,
        "history_used": len(history or []),
        "context_summary": context,
        "guardrails": {
            "llm_role": "explanation_and_decision_support_only",
            "deterministic_sources": ["PropagationEngine", "PredictionEngine", "RiskEngine", "SpectrumResource"],
        },
    }


def chat_with_agent(
    question: str,
    snapshot: SituationalSnapshot | None = None,
    history: list[dict[str, Any]] | None = None,
    tool_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    status = agent_status()
    question = (question or "").strip() or "请解释当前电磁态势风险。"
    intents = _question_intents(question)
    evidence, recommendations = _snapshot_evidence(snapshot)
    knowledge = _knowledge_records(question)
    tool_evidence = _tool_evidence(tool_context, intents)
    if status["mode"] == "online":
        try:
            return _online_answer(question, snapshot, history or [], evidence, recommendations, tool_evidence, knowledge)
        except Exception as exc:
            answer = _format_offline_answer(question, snapshot, evidence, tool_evidence, knowledge)
            return {
                "mode": "offline",
                "provider": "local-rules",
                "model": "local-rules",
                "answer": answer,
                "evidence": evidence + tool_evidence,
                "recommendations": recommendations,
                "knowledge": knowledge,
                "history_used": len(history or []),
                "warning": f"在线大模型暂不可用，已使用本地规则兜底：{exc}",
                "guardrails": {"llm_role": "explanation_and_decision_support_only", "llm_role_label": "仅用于解释与决策支撑"},
            }
    answer = _format_offline_answer(question, snapshot, evidence, tool_evidence, knowledge)
    return {
        "mode": "offline",
        "provider": status["provider"],
        "model": status["model"],
        "answer": answer,
        "evidence": evidence + tool_evidence,
        "recommendations": recommendations,
        "knowledge": knowledge,
        "history_used": len(history or []),
        "references": AGENT_REFERENCES,
        "guardrails": {"llm_role": "explanation_and_decision_support_only", "llm_role_label": "仅用于解释与决策支撑"},
    }
