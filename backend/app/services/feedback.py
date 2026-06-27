"""Weak-supervision feedback sample storage."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.config import settings


FEEDBACK_STORE = settings.data_dir / "feedback" / "weak_supervision_feedback.jsonl"


def _read_samples(limit: int = 50) -> list[dict[str, Any]]:
    if not FEEDBACK_STORE.exists():
        return []
    lines = FEEDBACK_STORE.read_text(encoding="utf-8").splitlines()
    samples: list[dict[str, Any]] = []
    for line in lines[-limit:]:
        try:
            samples.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return samples


def feedback_count() -> int:
    if not FEEDBACK_STORE.exists():
        return 0
    return sum(1 for _ in FEEDBACK_STORE.open("r", encoding="utf-8"))


def submit_feedback(payload: dict[str, Any]) -> dict[str, Any]:
    FEEDBACK_STORE.parent.mkdir(parents=True, exist_ok=True)
    sample = {
        "sample_id": payload.get("sample_id") or f"fb_{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S%f')}",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "source": payload.get("source", "manual"),
        "entity_type": payload.get("entity_type") or payload.get("type") or "situation_label",
        "entity_id": payload.get("entity_id") or payload.get("link_id") or payload.get("region") or "global",
        "label": payload.get("label") or payload.get("risk_level") or payload.get("correction") or "reviewed",
        "confidence": float(payload.get("confidence", 1.0)),
        "notes": payload.get("notes", ""),
        "payload": payload,
    }
    with FEEDBACK_STORE.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(sample, ensure_ascii=False) + "\n")
    return {"status": "accepted", "sample": sample, "feedback_samples": feedback_count(), "store": str(FEEDBACK_STORE)}


def list_feedback(limit: int = 50) -> dict[str, Any]:
    limit = max(1, min(int(limit), 500))
    return {"count": feedback_count(), "samples": _read_samples(limit), "store": str(FEEDBACK_STORE)}
