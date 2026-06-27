"""Offline-first AI agent for situation explanation."""

from __future__ import annotations

import os
from typing import Any

import httpx

from app.models.schemas import SituationalSnapshot


AGENT_REFERENCES = {
    "OpenAI-compatible Chat Completions": {
        "note": "The backend can call any provider exposing /chat/completions; API keys stay on the server side.",
        "env": ["LLM_PROVIDER", "LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL"],
    },
    "Local Rules": {
        "note": "When no key is configured, the agent uses deterministic ITU/snapshot rules and still returns evidence.",
    },
}

SYSTEM_PROMPT = """你是电磁干扰态势数字孪生系统的工程解释 Agent。
请用中文回答，必须结合当前快照中的具体数值。重点解释：风险原因、相关干扰源、传播/频谱指标、预测趋势和建议动作。
不要编造不存在的链路或干扰源；如果上下文不足，请明确说明。"""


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
            "ITU-R explanation",
            "risk reasoning",
            "frequency recommendation",
            "current snapshot summary",
            "OpenAI-compatible online chat when configured",
        ],
        "env_keys": ["LLM_PROVIDER", "LLM_API_KEY", "LLM_BASE_URL", "LLM_MODEL", "LLM_TIMEOUT_S"],
        "security_note": "LLM_API_KEY is read only by the backend and is never emitted to the frontend.",
    }


def _snapshot_evidence(snapshot: SituationalSnapshot | None) -> tuple[list[dict[str, Any]], list[str]]:
    if not snapshot:
        return [], []
    visible = [link for link in snapshot.links if link.visible]
    worst = sorted(visible, key=lambda link: (link.sinr_db, -len(link.active_jammers)))[:5]
    evidence = [
        {
            "link_id": link.link_id,
            "link_type": link.link_type.value,
            "source_id": link.source_id,
            "target_id": link.target_id,
            "risk_level": link.risk_level.value,
            "sinr_db": round(link.sinr_db, 2),
            "snr_db": round(link.snr_db, 2),
            "inr_db": round(link.inr_db, 2),
            "ber": link.ber,
            "capacity_mbps": round(link.capacity_mbps, 3),
            "availability_percent": link.availability.get("percent"),
            "center_freq_ghz": round(link.center_freq_hz / 1e9, 4) if link.center_freq_hz else None,
            "interference_power_dbm": round(link.interference_power_dbm, 2),
            "active_jammers": [item.get("id") for item in link.active_jammers],
        }
        for link in worst
    ]
    recommendations = []
    if worst:
        first = worst[0]
        recommendations.append(f"优先检查链路 {first.link_id}，当前 SINR={first.sinr_db:.1f} dB，风险等级为 {first.risk_level.value}。")
        if first.center_freq_hz:
            recommendations.append(f"可尝试将中心频率从 {first.center_freq_hz/1e9:.2f} GHz 偏移 200 MHz，并重新评估频谱冲突。")
        if first.active_jammers:
            recommendations.append(f"主导干扰源候选：{', '.join(item.get('id', '') for item in first.active_jammers[:3])}。")
    conflicts = (snapshot.spectrum_resources or {}).get("conflict_bins", [])[:3]
    for item in conflicts:
        recommendations.append(f"关注频段 {item.get('freq_range_ghz') or item.get('freq_range_hz')}，冲突风险 {item.get('risk_score')}。")
    return evidence, recommendations[:6]


def _compact_context(snapshot: SituationalSnapshot | None, evidence: list[dict[str, Any]]) -> str:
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
            f"{item['link_id']} risk={item['risk_level']} SINR={item['sinr_db']}dB "
            f"BER={item['ber']} capacity={item['capacity_mbps']}Mbps "
            f"jammers={item['active_jammers']}"
        )
    return "\n".join(lines)


def _offline_answer(question: str, snapshot: SituationalSnapshot | None, evidence: list[dict[str, Any]], recommendations: list[str]) -> str:
    q = (question or "").lower()
    if "itu" in q or "传播" in question or "雨衰" in question or "模型" in question:
        return (
            "系统采用 ITU-R P.525 自由空间损耗作为链路预算底座，并叠加 P.676 气体吸收、"
            "P.618 地空传播/闪烁框架和 P.838 雨衰工程近似。每条链路会输出 propagation_loss、"
            "link_budget、performance_metrics 和 physical_consistency，用于追溯损耗、功率、BER、容量和可用度。"
        )
    if "频" in question or "冲突" in question or "资源" in question:
        count = (snapshot.spectrum_resources or {}).get("summary", {}).get("conflict_count", 0) if snapshot else 0
        high = (snapshot.spectrum_resources or {}).get("summary", {}).get("high_risk_conflict_count", 0) if snapshot else 0
        return f"当前频谱资源模型按链路、频段、区域和干扰源生成冲突关系，检测到 {count} 个冲突项，其中高风险 {high} 个。建议优先查看 /api/v1/spectrum/conflicts 的排序结果。"
    if "预测" in question:
        return "预测接口会融合轨道外推和历史趋势，输出多窗口 forecast、未来高风险链路和置信度；可用 /api/v1/prediction/forecast 评估 30s、60s、300s、600s 窗口。"
    if evidence:
        top = evidence[0]
        jammer_text = ", ".join([j for j in top.get("active_jammers", []) if j]) or "未识别到显著活动干扰源"
        return (
            f"当前最高风险链路是 {top['link_id']}，SINR={top['sinr_db']} dB，INR={top['inr_db']} dB，"
            f"干扰功率约 {top['interference_power_dbm']} dBm，风险等级为 {top['risk_level']}。"
            f"主要依据是 SINR、BER={top['ber']}、容量={top['capacity_mbps']} Mbps 和活动干扰源 {jammer_text}。"
        )
    return "当前没有足够态势上下文。可先调用 /api/v1/situational/current，或在 /api/v1/agent/chat 中设置 include_context=true。"


def _online_answer(question: str, snapshot: SituationalSnapshot | None, history: list[dict[str, Any]], evidence: list[dict[str, Any]], recommendations: list[str]) -> dict[str, Any]:
    config = _agent_config()
    context = _compact_context(snapshot, evidence)
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "system", "content": f"当前态势上下文：\n{context}"},
    ]
    for item in (history or [])[-8:]:
        role = item.get("role")
        content = str(item.get("content", ""))[:2000]
        if role in {"user", "assistant"} and content:
            messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": question})
    payload = {"model": config["model"], "messages": messages, "temperature": 0.2, "max_tokens": 900}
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
        "evidence": evidence,
        "recommendations": recommendations,
        "history_used": len(history or []),
        "context_summary": context,
    }


def chat_with_agent(question: str, snapshot: SituationalSnapshot | None = None, history: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    status = agent_status()
    evidence, recommendations = _snapshot_evidence(snapshot)
    question = (question or "").strip()
    if not question:
        question = "请解释当前电磁态势风险。"
    if status["mode"] == "online":
        try:
            return _online_answer(question, snapshot, history or [], evidence, recommendations)
        except Exception as exc:
            answer = _offline_answer(question, snapshot, evidence, recommendations)
            return {
                "mode": "offline",
                "provider": "local-rules",
                "model": "local-rules",
                "answer": answer,
                "evidence": evidence,
                "recommendations": recommendations,
                "history_used": len(history or []),
                "warning": f"online LLM unavailable, used offline fallback: {exc}",
            }
    answer = _offline_answer(question, snapshot, evidence, recommendations)
    return {
        "mode": "offline",
        "provider": status["provider"],
        "model": status["model"],
        "answer": answer,
        "evidence": evidence,
        "recommendations": recommendations,
        "history_used": len(history or []),
        "references": AGENT_REFERENCES,
    }
