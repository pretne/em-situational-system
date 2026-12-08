"""Unified OpenAI-compatible LLM gateway with offline-first guardrails."""

from __future__ import annotations

import logging
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable
from uuid import uuid4

import httpx


logger = logging.getLogger(__name__)
SUPPORTED_ONLINE_PROVIDERS = {"openai", "openai_compatible"}
TRANSIENT_STATUS_CODES = {408, 409, 425, 429, 500, 502, 503, 504}


@dataclass(frozen=True)
class LLMConfig:
    provider: str
    api_key: str
    base_url: str
    model: str
    timeout_s: float = 20.0
    token_budget: int = 6000
    wire_api: str = "chat_completions"
    reasoning_effort: str | None = None
    disable_response_storage: bool = True

    @property
    def online(self) -> bool:
        return bool(self.api_key) and self.provider in SUPPORTED_ONLINE_PROVIDERS


def _bounded_float(value: str, default: float, low: float, high: float) -> float:
    try:
        return max(low, min(high, float(value)))
    except (TypeError, ValueError):
        return default


def _bounded_int(value: str, default: int, low: int, high: int) -> int:
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return default


def _env_bool(value: str, default: bool) -> bool:
    normalized = (value or "").strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    return default


def llm_config_from_env() -> LLMConfig:
    return LLMConfig(
        provider=os.getenv("LLM_PROVIDER", "offline").strip().lower(),
        api_key=os.getenv("LLM_API_KEY", "").strip(),
        base_url=os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").strip().rstrip("/"),
        model=os.getenv("LLM_MODEL", "gpt-4o-mini").strip(),
        timeout_s=_bounded_float(os.getenv("LLM_TIMEOUT_S", "20"), 20.0, 1.0, 180.0),
        token_budget=_bounded_int(os.getenv("LLM_TOKEN_BUDGET", "6000"), 6000, 256, 20000),
        wire_api=os.getenv("LLM_WIRE_API", "chat_completions").strip().lower(),
        reasoning_effort=os.getenv("LLM_REASONING_EFFORT", "").strip().lower() or None,
        disable_response_storage=_env_bool(os.getenv("LLM_DISABLE_RESPONSE_STORAGE", "true"), True),
    )


def estimate_tokens(text: str) -> int:
    return max(1, len(text or "") // 4)


def truncate_to_budget(text: str, token_budget: int) -> str:
    char_budget = max(256, token_budget * 4)
    if len(text or "") <= char_budget:
        return text
    return text[:char_budget] + "...[truncated_by_llm_gateway]"


def _error_details(exc: Exception) -> tuple[str, bool]:
    if isinstance(exc, httpx.TimeoutException):
        return "timeout", True
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        return f"http_{status}", status in TRANSIENT_STATUS_CODES
    if isinstance(exc, httpx.RequestError):
        return "network_error", True
    if isinstance(exc, (ValueError, TypeError, KeyError, IndexError)):
        return "invalid_response", False
    return "provider_error", False


def _provider_error_code(exc: Exception, api_key: str) -> str | None:
    if not isinstance(exc, httpx.HTTPStatusError):
        return None
    try:
        payload = exc.response.json()
    except ValueError:
        return None
    error = payload.get("error", payload) if isinstance(payload, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    if isinstance(code, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,64}", code) and (not api_key or api_key not in code):
        return code
    return None


class LLMGateway:
    """Small gateway shared by all LLM-assisted, non-controlling features."""

    def __init__(
        self,
        config: LLMConfig | None = None,
        client_factory: Callable[..., Any] | None = None,
    ):
        self.config = config or llm_config_from_env()
        self.client_factory = client_factory or httpx.Client

    def status(self) -> dict[str, Any]:
        provider = self.config.provider if self.config.online else "local-rules"
        model = self.config.model if self.config.online else "local-rules"
        return {
            "mode": "online" if self.config.online else "offline",
            "provider": provider,
            "model": model,
            "has_api_key": bool(self.config.api_key),
            "timeout_s": self.config.timeout_s,
            "token_budget": self.config.token_budget,
            "wire_api": self.config.wire_api,
            "reasoning_effort": self.config.reasoning_effort,
            "response_storage_disabled": self.config.disable_response_storage,
            "env_keys": [
                "LLM_PROVIDER",
                "LLM_API_KEY",
                "LLM_BASE_URL",
                "LLM_MODEL",
                "LLM_TIMEOUT_S",
                "LLM_TOKEN_BUDGET",
                "LLM_WIRE_API",
                "LLM_REASONING_EFFORT",
                "LLM_DISABLE_RESPONSE_STORAGE",
            ],
            "security_note": "LLM_API_KEY 仅由后端读取，不会返回给前端。",
        }

    @staticmethod
    def guardrails(extra: dict[str, Any] | None = None) -> dict[str, Any]:
        return {
            "llm_role": "explanation_and_decision_support_only",
            "llm_role_label": "仅用于解释、审阅、建议与草案生成",
            "no_direct_control": True,
            "requires_external_confirmation": True,
            **(extra or {}),
        }

    @staticmethod
    def _metadata(request_id: str, started: float) -> dict[str, Any]:
        return {
            "request_id": request_id,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "latency_ms": round((time.perf_counter() - started) * 1000, 2),
        }

    def fallback_response(
        self,
        answer: str,
        *,
        evidence: list[dict[str, Any]] | None = None,
        recommendations: list[Any] | None = None,
        warning: str | None = None,
        error_type: str | None = None,
        confidence: float = 0.55,
        guardrails: dict[str, Any] | None = None,
        feature_name: str = "unspecified",
        request_id: str | None = None,
        started: float | None = None,
        **extra: Any,
    ) -> dict[str, Any]:
        started = time.perf_counter() if started is None else started
        request_id = request_id or uuid4().hex
        result = {
            **self._metadata(request_id, started),
            "mode": "offline",
            "provider": "local-rules",
            "model": "local-rules",
            "requested_model": self.config.model,
            "response_model": "local-rules",
            "system_fingerprint": None,
            "answer": answer,
            "evidence": evidence or [],
            "recommendations": recommendations or [],
            "confidence": confidence,
            "fallback_used": True,
            "token_usage": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "estimated": True},
            "guardrails": self.guardrails(guardrails),
            **({"warning": warning} if warning else {}),
            **({"error_type": error_type} if error_type else {}),
            **extra,
        }
        logger.info(
            "llm_feature=%s request_id=%s mode=offline fallback=true error_type=%s latency_ms=%s",
            feature_name,
            request_id,
            error_type or "offline_configured",
            result["latency_ms"],
        )
        return result

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.2,
        max_tokens: int = 1100,
        fallback_answer: str = "",
        evidence: list[dict[str, Any]] | None = None,
        recommendations: list[Any] | None = None,
        guardrails: dict[str, Any] | None = None,
        feature_name: str = "unspecified",
        **extra: Any,
    ) -> dict[str, Any]:
        request_id = uuid4().hex
        started = time.perf_counter()
        prompt_text = "\n".join(item.get("content", "") for item in messages)
        prompt_tokens = estimate_tokens(prompt_text)
        if not self.config.online:
            return self.fallback_response(
                fallback_answer,
                evidence=evidence,
                recommendations=recommendations,
                confidence=0.58,
                guardrails=guardrails,
                feature_name=feature_name,
                request_id=request_id,
                started=started,
                **extra,
            )
        if prompt_tokens > self.config.token_budget:
            per_message_budget = self.config.token_budget // max(len(messages), 1)
            messages = [{**item, "content": truncate_to_budget(item.get("content", ""), per_message_budget)} for item in messages]
            prompt_text = "\n".join(item.get("content", "") for item in messages)
            prompt_tokens = estimate_tokens(prompt_text)

        use_responses_api = self.config.wire_api == "responses"
        if use_responses_api:
            payload = {
                "model": self.config.model,
                "input": messages,
                "temperature": temperature,
                "max_output_tokens": max_tokens,
                "store": not self.config.disable_response_storage,
            }
            if self.config.reasoning_effort:
                payload["reasoning"] = {"effort": self.config.reasoning_effort}
            endpoint = f"{self.config.base_url}/responses"
        else:
            payload = {
                "model": self.config.model,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
            endpoint = f"{self.config.base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {self.config.api_key}", "Content-Type": "application/json"}
        data: dict[str, Any] | None = None
        last_error_type = "provider_error"
        for attempt in range(2):
            try:
                with self.client_factory(timeout=self.config.timeout_s) as client:
                    response = client.post(endpoint, json=payload, headers=headers)
                    response.raise_for_status()
                    parsed = response.json()
                if not isinstance(parsed, dict):
                    raise ValueError("provider response must be an object")
                data = parsed
                break
            except Exception as exc:
                last_error_type, retryable = _error_details(exc)
                logger.warning(
                    "llm_feature=%s request_id=%s attempt=%s error_type=%s retryable=%s",
                    feature_name,
                    request_id,
                    attempt + 1,
                    last_error_type,
                    retryable,
                )
                if not retryable or attempt == 1:
                    code = _provider_error_code(exc, self.config.api_key)
                    return self.fallback_response(
                        fallback_answer,
                        evidence=evidence,
                        recommendations=recommendations,
                        warning=f"在线大模型不可用（{last_error_type}），已使用本地规则兜底。",
                        error_type=last_error_type,
                        confidence=0.5,
                        guardrails=guardrails,
                        feature_name=feature_name,
                        request_id=request_id,
                        started=started,
                        **{**extra, **({"provider_error_code": code} if code else {})},
                    )

        try:
            if use_responses_api:
                answer = str((data or {}).get("output_text") or "").strip()
                if not answer:
                    output_parts = []
                    for output_item in (data or {}).get("output") or []:
                        for content_item in output_item.get("content") or []:
                            if content_item.get("type") in {"output_text", "text"} and content_item.get("text"):
                                output_parts.append(str(content_item["text"]))
                    answer = "\n".join(output_parts).strip()
            else:
                answer = str(data["choices"][0]["message"]["content"]).strip() if data else ""
            if not answer:
                raise ValueError("empty content")
        except (KeyError, IndexError, TypeError, ValueError):
            return self.fallback_response(
                fallback_answer,
                evidence=evidence,
                recommendations=recommendations,
                warning="在线大模型返回格式无效，已使用本地规则兜底。",
                error_type="invalid_response",
                confidence=0.5,
                guardrails=guardrails,
                feature_name=feature_name,
                request_id=request_id,
                started=started,
                **extra,
            )

        usage = data.get("usage") or {}
        prompt_token_key = "input_tokens" if use_responses_api else "prompt_tokens"
        completion_token_key = "output_tokens" if use_responses_api else "completion_tokens"
        completion_tokens = usage.get(completion_token_key) or estimate_tokens(answer)
        total_tokens = usage.get("total_tokens") or prompt_tokens + completion_tokens
        response_model = str((data or {}).get("model") or self.config.model)
        result = {
            **self._metadata(request_id, started),
            "mode": "online",
            "provider": self.config.provider,
            "model": response_model,
            "requested_model": self.config.model,
            "response_model": response_model,
            "system_fingerprint": (data or {}).get("system_fingerprint"),
            "answer": answer,
            "evidence": evidence or [],
            "recommendations": recommendations or [],
            "confidence": 0.72,
            "fallback_used": False,
            "token_usage": {
                "prompt_tokens": usage.get(prompt_token_key, prompt_tokens),
                "completion_tokens": completion_tokens,
                "total_tokens": total_tokens,
                "estimated": not bool(usage),
            },
            "guardrails": self.guardrails(guardrails),
            **extra,
        }
        logger.info(
            "llm_feature=%s request_id=%s mode=online fallback=false latency_ms=%s total_tokens=%s",
            feature_name,
            request_id,
            result["latency_ms"],
            total_tokens,
        )
        return result
