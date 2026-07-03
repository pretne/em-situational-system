"""Situation heatmap aggregation."""

from __future__ import annotations

from typing import Any

from app.models.schemas import SituationalSnapshot


def build_situation_heatmap(snapshot: SituationalSnapshot, spectrum_resources: dict[str, Any]) -> dict[str, Any]:
    cells = []
    for link in snapshot.links:
        if not link.visible:
            continue
        score = max(0.0, min(100.0, (15.0 - link.sinr_db) * 6.0))
        if score <= 0:
            continue
        dominant = (link.active_jammers or [{}])[0]
        cells.append({
            "id": link.link_id,
            "region": "ground-space" if link.link_type.value == "sgl" else "inter-satellite",
            "risk_score": round(score, 2),
            "risk_level": link.risk_level.value,
            "center_freq_hz": link.center_freq_hz,
            "dominant_frequency_hz": link.center_freq_hz,
            "dominant_jammer_id": dominant.get("id"),
            "dominant_interference_mode": dominant.get("mode"),
            "sinr_db": round(link.sinr_db, 2),
            "confidence": link.confidence,
            "uncertainty": round(1.0 - link.confidence, 3),
        })
    cells = sorted(cells, key=lambda item: item["risk_score"], reverse=True)
    by_region: dict[str, dict[str, Any]] = {}
    for cell in cells:
        region = by_region.setdefault(cell["region"], {"region": cell["region"], "count": 0, "max_risk": 0.0, "dominant_jammers": set()})
        region["count"] += 1
        region["max_risk"] = max(region["max_risk"], cell["risk_score"])
        if cell.get("dominant_jammer_id"):
            region["dominant_jammers"].add(cell["dominant_jammer_id"])
    top_regions = []
    for value in by_region.values():
        top_regions.append({**value, "dominant_jammers": sorted(value["dominant_jammers"])[:5]})
    top_regions.sort(key=lambda item: item["max_risk"], reverse=True)
    return {
        "summary": {
            "hotspot_count": len(cells),
            "max_risk": cells[0]["risk_score"] if cells else 0.0,
            "top_conflict_count": len(spectrum_resources.get("conflict_bins", [])),
            "rem_method": "physics_constrained_radio_environment_map",
            "dominant_interference_modes": sorted({cell.get("dominant_interference_mode") for cell in cells if cell.get("dominant_interference_mode")}),
        },
        "cells": cells[:160],
        "top_regions": top_regions,
    }

