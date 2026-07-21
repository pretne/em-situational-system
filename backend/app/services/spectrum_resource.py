"""Spectrum resource mapping and conflict analysis."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from app.models.schemas import LinkState, ScenarioConfig, SituationalSnapshot


def _range_hz(center: float, bandwidth: float) -> tuple[float, float]:
    return center - bandwidth / 2, center + bandwidth / 2


def _overlap_fraction(left: tuple[float, float], right: tuple[float, float]) -> float:
    overlap = max(0.0, min(left[1], right[1]) - max(left[0], right[0]))
    return min(1.0, overlap / max(left[1] - left[0], 1.0))


def _relation(left: tuple[float, float], right: tuple[float, float]) -> str:
    overlap = max(0.0, min(left[1], right[1]) - max(left[0], right[0]))
    if overlap <= 0:
        gap = max(left[0], right[0]) - min(left[1], right[1])
        return "adjacent_channel" if gap <= max(left[1] - left[0], right[1] - right[0]) else "separated"
    if overlap >= min(left[1] - left[0], right[1] - right[0]) * 0.8:
        return "co_channel"
    return "partial_overlap"
def _conflict_type(relation: str, overlap: float, source_kind: str) -> str:
    if relation == "co_channel":
        return "co_channel"
    if relation == "adjacent_channel":
        return "adjacent_channel"
    if relation == "partial_overlap" and overlap >= 0.5:
        return "in_band_overlap"
    if relation == "partial_overlap":
        return "spectrum_conflict"
    if source_kind == "link_jammer" and overlap > 0:
        return "out_of_band_leakage"
    return "spectrum_conflict"


def _region_for_link(link: LinkState) -> str:
    if link.link_type.value == "sgl":
        return "ground-space"
    return "inter-satellite"


def _risk_score(link: LinkState) -> float:
    if not link.visible:
        return 0.0
    score = max(0.0, min(100.0, (15.0 - link.sinr_db) * 6.0))
    if link.interference_power_dbm > -90:
        score += 8.0
    return round(min(score, 100.0), 2)


def build_spectrum_resource_model(snapshot: SituationalSnapshot, scenario: ScenarioConfig) -> dict[str, Any]:
    allocations = []
    visible_links = [link for link in snapshot.links if link.visible and link.center_freq_hz > 0]
    for link in visible_links:
        low, high = _range_hz(link.center_freq_hz, link.bandwidth_hz)
        allocations.append({
            "link_id": link.link_id,
            "link_type": link.link_type.value,
            "source_id": link.source_id,
            "target_id": link.target_id,
            "freq_range_hz": [low, high],
            "center_freq_hz": link.center_freq_hz,
            "bandwidth_hz": link.bandwidth_hz,
            "risk_level": link.risk_level.value,
            "risk_score": _risk_score(link),
            "sinr_db": round(link.sinr_db, 2),
            "ber": link.ber,
            "capacity_mbps": link.capacity_mbps,
            "availability_percent": link.availability.get("percent", 0.0),
            "region": _region_for_link(link),
            "service_id": f"svc_{link.link_type.value}_{link.source_id}",
            "active_jammers": link.active_jammers,
        })

    link_conflicts = []
    for index, left in enumerate(visible_links):
        left_range = _range_hz(left.center_freq_hz, left.bandwidth_hz)
        for right in visible_links[index + 1:]:
            right_range = _range_hz(right.center_freq_hz, right.bandwidth_hz)
            relation = _relation(left_range, right_range)
            if relation == "separated":
                continue
            overlap = _overlap_fraction(left_range, right_range)
            risk = round(min(100.0, (_risk_score(left) + _risk_score(right)) / 2 + overlap * 30), 2)
            link_conflicts.append({
                "kind": "link_link",
                "left_link_id": left.link_id,
                "right_link_id": right.link_id,
                "relation": relation,
                "conflict_type": _conflict_type(relation, overlap, "link_link"),
                "overlap": round(overlap, 3),
                "risk_score": risk,
                "freq_range_hz": [max(left_range[0], right_range[0]), min(left_range[1], right_range[1])],
            })

    jammer_conflicts = []
    for link in visible_links:
        link_range = _range_hz(link.center_freq_hz, link.bandwidth_hz)
        for jammer in scenario.jammers:
            jam_range = _range_hz(jammer.center_freq_hz, jammer.bandwidth_hz)
            relation = _relation(link_range, jam_range)
            if relation == "separated":
                continue
            overlap = _overlap_fraction(link_range, jam_range)
            risk = round(min(100.0, _risk_score(link) + overlap * 35), 2)
            jammer_conflicts.append({
                "kind": "link_jammer",
                "link_id": link.link_id,
                "jammer_id": jammer.id,
                "jammer_mode": jammer.jamming_style.value,
                "relation": relation,
                "conflict_type": _conflict_type(relation, overlap, "link_jammer"),
                "overlap": round(overlap, 3),
                "risk_score": risk,
                "freq_range_hz": [max(link_range[0], jam_range[0]), min(link_range[1], jam_range[1])],
            })

    occupancy = defaultdict(lambda: {"link_count": 0, "max_risk": 0.0})
    for allocation in allocations:
        band = f"{round(allocation['center_freq_hz'] / 1e9, 1)}GHz"
        occupancy[band]["link_count"] += 1
        occupancy[band]["max_risk"] = max(occupancy[band]["max_risk"], allocation["risk_score"])

    conflicts = sorted(link_conflicts + jammer_conflicts, key=lambda item: item["risk_score"], reverse=True)
    return {
        "summary": {
            "allocation_count": len(allocations),
            "conflict_count": len(conflicts),
            "high_risk_conflict_count": sum(1 for item in conflicts if item["risk_score"] >= 60),
            "dominant_jammer_ids": list({item.get("jammer_id") for item in jammer_conflicts[:8] if item.get("jammer_id")}),
            "conflict_types": sorted({item.get("conflict_type") for item in conflicts if item.get("conflict_type")}),
        },
        "allocations": allocations[:240],
        "conflicts": conflicts[:240],
        "occupancy": dict(occupancy),
        "conflict_bins": conflicts[:32],
    }


def filter_spectrum_resources(model: dict[str, Any], link_type: str | None = None, freq_min_hz: float | None = None, freq_max_hz: float | None = None, node: str | None = None, region: str | None = None, risk_min: float | None = None) -> dict[str, Any]:
    allocations = model.get("allocations", [])
    result = []
    for item in allocations:
        if link_type and link_type != "all" and item.get("link_type") != link_type:
            continue
        if freq_min_hz is not None and item.get("freq_range_hz", [0, 0])[1] < freq_min_hz:
            continue
        if freq_max_hz is not None and item.get("freq_range_hz", [0, 0])[0] > freq_max_hz:
            continue
        if node and node not in {item.get("source_id"), item.get("target_id")}:
            continue
        if region and region != "global" and item.get("region") != region:
            continue
        if risk_min is not None and item.get("risk_score", 0) < risk_min:
            continue
        result.append(item)
    filtered_conflicts = []
    result_ids = {item.get("link_id") for item in result}
    for conflict in model.get("conflicts", []):
        link_ids = {conflict.get("link_id"), conflict.get("left_link_id"), conflict.get("right_link_id")} - {None}
        if result_ids and not (link_ids & result_ids):
            continue
        if risk_min is not None and conflict.get("risk_score", 0) < risk_min:
            continue
        filtered_conflicts.append(conflict)

    filtered = dict(model)
    filtered["allocations"] = result
    filtered["conflicts"] = filtered_conflicts
    filtered["conflict_bins"] = filtered_conflicts[:32]
    filtered["summary"] = {
        **model.get("summary", {}),
        "filtered_allocation_count": len(result),
        "filtered_conflict_count": len(filtered_conflicts),
        "filtered_high_risk_conflict_count": sum(1 for item in filtered_conflicts if item["risk_score"] >= 60),
    }
    return filtered


