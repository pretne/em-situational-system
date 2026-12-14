"""Scenario loading and simulation orchestration."""

from __future__ import annotations

import json
import math
from uuid import uuid4
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from app.config import settings
from app.models.schemas import (
    AgentChatRequest,
    AnalysisScopeRequest,
    CompletionRequest,
    DataMode,
    DataSourceInfo,
    DownstreamAlert,
    ForecastRequest,
    JammerModel,
    LLMResearchBenchmarkRequest,
    PCFEvidencePreviewRequest,
    PredictionRequest,
    ScenarioConfig,
    ScenarioModeStatus,
    SituationalSnapshot,
)
from app.services.agent import agent_status, chat_with_agent
from app.services.completion import CompletionEngine
from app.services.cognitive import CognitiveEngine
from app.services.data_source import DataSourceService
from app.services.feedback import feedback_count, list_feedback, submit_feedback
from app.services.heatmap import build_situation_heatmap
from app.services.jammer import JammerEngine
from app.services.llm_gateway import LLMGateway
from app.services.llm_research import run_grounding_benchmark
from app.services.pcf_rag import build_evidence_graph, select_minimal_evidence
from app.services.nl2scene import nl2scene_service
from app.services.orbit import OrbitEngine, generate_orbital_elements_constellation, generate_walker_constellation, load_satellites_from_tle_text
from app.services.prediction import PredictionEngine
from app.services.propagation import ITU_REFERENCES, PropagationEngine
from app.services.real_data import RealObservationRepository
from app.services.risk import RiskEngine
from app.services.situational import SituationalEngine
from app.services.spectrum_resource import build_spectrum_resource_model, filter_spectrum_resources


class SimulationManager:
    """Central orchestrator for the EMS platform."""

    def __init__(self):
        self.scenario: ScenarioConfig | None = None
        self.satellites = []
        self.orbit: OrbitEngine | None = None
        self.jammer_engine: JammerEngine | None = None
        self.propagation: PropagationEngine | None = None
        self.situational: SituationalEngine | None = None
        self.completion: CompletionEngine | None = None
        self.prediction: PredictionEngine | None = None
        self.risk: RiskEngine | None = None
        self.cognitive = CognitiveEngine()
        self.current_time: datetime | None = None
        self.data_source_service = DataSourceService()
        self.data_sources: list[DataSourceInfo] = []
        self.real_observations = RealObservationRepository()
        self.mode_paths = {DataMode.SIMULATION: "demo_leo_v0.json", DataMode.ONLINE: "tle_online_v0.json"}
        self.current_mode = DataMode.ONLINE
        self.current_scenario_path = ""
        self.analysis_scope: dict = {"region": "global"}
        self._history: list[SituationalSnapshot] = []
        self._alerts: list[DownstreamAlert] = []
        self._snapshot_cache_key = None
        self._snapshot_cache: SituationalSnapshot | None = None

    def _build_satellites_from_constellation(self, constellation: dict, epoch: datetime, scenario_dir: Path) -> tuple[list, list[DataSourceInfo]]:
        constellation_type = constellation.get("type", "walker")
        if constellation_type == "tle":
            limit = constellation.get("limit")
            if constellation.get("tle_text"):
                tle_text = constellation["tle_text"]
                return load_satellites_from_tle_text(tle_text, limit=limit), [self.data_source_service.describe_embedded_tle(tle_text)]
            if constellation.get("tle_source"):
                tle_text, source_info = self.data_source_service.resolve_tle(str(constellation["tle_source"]), scenario_dir)
                return load_satellites_from_tle_text(tle_text, limit=limit), [source_info]
            raise ValueError("TLE constellation requires `tle_text` or `tle_source`")
        if constellation_type == "orbital_elements":
            records = constellation.get("records") or constellation.get("orbital_elements") or constellation.get("custom_orbits") or []
            return generate_orbital_elements_constellation(records, epoch), []
        if constellation_type != "walker":
            raise ValueError(f"Unsupported constellation type: {constellation_type}")
        satellites = generate_walker_constellation(
            planes=constellation["planes"],
            sats_per_plane=constellation["sats_per_plane"],
            altitude_km=constellation["altitude_km"],
            inclination_deg=constellation["inclination_deg"],
            epoch=epoch,
        )
        return satellites, []

    @staticmethod
    def _source_from_spec(spec) -> str | None:
        if isinstance(spec, str):
            return spec
        if isinstance(spec, dict):
            return spec.get("source") or spec.get("url") or spec.get("path")
        return None

    def _merge_external_jammers(self, data: dict, scenario_dir: Path) -> list[DataSourceInfo]:
        external_sources = data.get("external_sources") or {}
        spec = external_sources.get("jammers")
        source = self._source_from_spec(spec)
        if not source:
            return []
        records, info = self.data_source_service.load_records(source, scenario_dir, "jammers")
        mode = spec.get("mode", "append") if isinstance(spec, dict) else "append"
        jammers = [JammerModel(**record).model_dump(mode="json") for record in records]
        data["jammers"] = jammers if mode == "replace" else list(data.get("jammers", [])) + jammers
        return [info]

    def _load_real_observations(self, scenario_dir: Path, scenario: ScenarioConfig) -> tuple[RealObservationRepository, list[DataSourceInfo]]:
        external_sources = scenario.external_sources or {}
        tolerance_sec = external_sources.get("tolerance_sec", 300.0)
        infos: list[DataSourceInfo] = []
        spectrum_records = []
        link_records = []
        spectrum_source = self._source_from_spec(external_sources.get("spectrum_observations"))
        if spectrum_source:
            spectrum_records, info = self.data_source_service.load_records(spectrum_source, scenario_dir, "spectrum_observations")
            infos.append(info)
        link_source = self._source_from_spec(external_sources.get("link_observations"))
        if link_source:
            link_records, info = self.data_source_service.load_records(link_source, scenario_dir, "link_observations")
            infos.append(info)
        return RealObservationRepository(spectrum_records=spectrum_records, link_records=link_records, tolerance_sec=float(tolerance_sec) if tolerance_sec is not None else None), infos

    def load_scenario(self, scenario_path: str | Path, mode: DataMode | None = None) -> ScenarioConfig:
        path = Path(scenario_path)
        if not path.is_absolute():
            path = settings.data_dir / "scenarios" / path
        with open(path, encoding="utf-8-sig") as handle:
            data = json.load(handle)
        pre_sources = self._merge_external_jammers(data, path.parent)
        if isinstance(data.get("epoch"), str):
            data["epoch"] = datetime.fromisoformat(data["epoch"].replace("Z", "+00:00"))
        scenario = ScenarioConfig(**data)
        constellation = scenario.constellation
        epoch = scenario.epoch
        if epoch.tzinfo is None:
            epoch = epoch.replace(tzinfo=timezone.utc)
        satellites, sources = self._build_satellites_from_constellation(constellation, epoch, path.parent)
        observations, observation_sources = self._load_real_observations(path.parent, scenario)
        orbit = OrbitEngine(satellites, scenario.ground_stations, altitude_km=constellation.get("altitude_km", 550),
                            inclination_deg=constellation.get("inclination_deg", 53), epoch=epoch)
        jammer_engine = JammerEngine(scenario.jammers)
        propagation = PropagationEngine(orbit, jammer_engine)
        # Finish validating carrier references before replacing the active simulation.
        situational = SituationalEngine(orbit, propagation, scenario, observations)
        self.scenario = scenario
        self.satellites = satellites
        self.data_sources = pre_sources + sources + observation_sources
        self.real_observations = observations
        self.orbit = orbit
        self.jammer_engine = jammer_engine
        self.propagation = propagation
        self.situational = situational
        self.completion = CompletionEngine()
        self.prediction = PredictionEngine(self.orbit, self.propagation, self.scenario)
        self.risk = RiskEngine(self.scenario)
        self.current_time = epoch
        self.current_scenario_path = path.name
        self.current_mode = mode or self._infer_mode(path.name, constellation)
        self._history.clear()
        self._alerts.clear()
        self._snapshot_cache_key = None
        self._snapshot_cache = None
        return self.scenario

    def _infer_mode(self, scenario_name: str, constellation: dict | None = None) -> DataMode:
        if scenario_name == self.mode_paths[DataMode.ONLINE]:
            return DataMode.ONLINE
        constellation = constellation or {}
        if str(constellation.get("tle_source", "")).startswith(("http://", "https://")):
            return DataMode.ONLINE
        return DataMode.SIMULATION

    def set_mode(self, mode: DataMode) -> ScenarioModeStatus:
        self.load_scenario(self.mode_paths[mode], mode=mode)
        return self.get_mode_status()

    def get_mode_status(self) -> ScenarioModeStatus:
        return ScenarioModeStatus(mode=self.current_mode, scenario_path=self.current_scenario_path, scenario_id=self.scenario.scenario_id if self.scenario else "", scenario_name=self.scenario.name if self.scenario else "", data_sources=self.get_data_sources())
    def _apply_analysis_scope(self, snap: SituationalSnapshot) -> SituationalSnapshot:
        scope = self.analysis_scope or {}
        freq_min = scope.get("freq_min_hz")
        freq_max = scope.get("freq_max_hz")
        lat_min = scope.get("lat_min")
        lat_max = scope.get("lat_max")
        lon_min = scope.get("lon_min")
        lon_max = scope.get("lon_max")
        region = str(scope.get("region") or "global").lower()
        if not any(value is not None for value in [freq_min, freq_max, lat_min, lat_max, lon_min, lon_max]) and region in {"", "global", "all"}:
            return snap

        def position_in_bounds(entity_id: str) -> bool:
            if not self.orbit or not self.current_time or entity_id in self.orbit.ground_stations:
                gs = self.orbit.ground_stations.get(entity_id) if self.orbit else None
                if not gs:
                    return True
                lat, lon = gs.latitude, gs.longitude
            else:
                try:
                    pos = self.orbit.propagate(entity_id, self.current_time)
                    lat, lon = pos.get("latitude"), pos.get("longitude")
                except Exception:
                    return True
            if lat is None or lon is None:
                return True
            if lat_min is not None and lat < float(lat_min):
                return False
            if lat_max is not None and lat > float(lat_max):
                return False
            if lon_min is not None and lon < float(lon_min):
                return False
            if lon_max is not None and lon > float(lon_max):
                return False
            return True

        filtered = []
        for link in snap.links:
            if freq_min is not None and link.center_freq_hz < float(freq_min):
                continue
            if freq_max is not None and link.center_freq_hz > float(freq_max):
                continue
            if region in {"ground-space", "sgl"} and link.link_type.value != "sgl":
                continue
            if region in {"inter-satellite", "isl"} and link.link_type.value != "isl":
                continue
            if any(value is not None for value in [lat_min, lat_max, lon_min, lon_max]):
                if not (position_in_bounds(link.source_id) or position_in_bounds(link.target_id)):
                    continue
            filtered.append(link)
        scoped = snap.model_copy(deep=True)
        scoped.links = filtered
        if scoped.multiband is not None:
            retained = {link.link_id for link in filtered}
            scoped.multiband = {k: v for k, v in scoped.multiband.items() if k in retained}
        scoped.kpi = {**scoped.kpi, "analysis_scope_applied": True, "analysis_scope": scope}
        return scoped

    def _generated_scenario_path(self, name: str) -> Path:
        generated_dir = settings.data_dir / "generated"
        generated_dir.mkdir(parents=True, exist_ok=True)
        return generated_dir / name

    def _base_scenario_data(self) -> dict:
        if not self.scenario:
            self.load_scenario(self.mode_paths[DataMode.SIMULATION], mode=DataMode.SIMULATION)
        data = self.scenario.model_dump(mode="json")
        data["epoch"] = self.current_time.isoformat() if self.current_time else data.get("epoch")
        return data

    def _load_generated_scenario(self, filename: str, data: dict) -> dict:
        path = self._generated_scenario_path(filename)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        scenario = self.load_scenario(path, mode=DataMode.SIMULATION)
        return {"status": "ok", "scenario_id": scenario.scenario_id, "name": scenario.name, "scenario_path": str(path), "satellite_count": len(self.satellites), "orbit_source": self.orbit_catalog()["orbit_source"]}

    def generate_constellation(self, payload: dict) -> dict:
        data = self._base_scenario_data()
        count = int(payload.get("satellite_count") or payload.get("satellites") or payload.get("count") or 50)
        planes = max(1, int(payload.get("planes") or payload.get("orbit_plane_count") or round(count ** 0.5)))
        sats_per_plane = max(1, int(payload.get("sats_per_plane") or math.ceil(count / planes)))
        data["scenario_id"] = str(payload.get("scenario_id") or f"generated_walker_{planes}x{sats_per_plane}")
        data["name"] = str(payload.get("name") or f"Generated Walker {planes}x{sats_per_plane}")
        data["constellation"] = {
            "type": "walker",
            "planes": planes,
            "sats_per_plane": sats_per_plane,
            "altitude_km": float(payload.get("altitude_km", 550.0)),
            "inclination_deg": float(payload.get("inclination_deg", 53.0)),
        }
        return self._load_generated_scenario("generated_constellation.json", data)

    def load_tle_catalog(self, payload: dict) -> dict:
        tle_text = str(payload.get("tle_text") or payload.get("text") or "")
        if not tle_text.strip():
            raise ValueError("tle_text is required")
        data = self._base_scenario_data()
        data["scenario_id"] = str(payload.get("scenario_id") or "loaded_tle_catalog")
        data["name"] = str(payload.get("name") or "Loaded TLE Catalog")
        data["constellation"] = {"type": "tle", "tle_text": tle_text, "limit": payload.get("limit")}
        return self._load_generated_scenario("loaded_tle_catalog.json", data)

    def load_orbital_elements(self, payload: dict) -> dict:
        records = payload.get("orbital_elements") or payload.get("custom_orbits") or payload.get("records") or []
        if not isinstance(records, list) or not records:
            raise ValueError("orbital_elements records are required")
        data = self._base_scenario_data()
        data["scenario_id"] = str(payload.get("scenario_id") or "loaded_orbital_elements")
        data["name"] = str(payload.get("name") or "Loaded Orbital Elements")
        data["constellation"] = {"type": "orbital_elements", "records": records}
        return self._load_generated_scenario("loaded_orbital_elements.json", data)

    def tle_catalog(self) -> dict:
        tle_items = [sat for sat in self.satellites if sat.tle_line1.startswith("1 ") and sat.tle_line2.startswith("2 ")]
        return {
            "orbit_source": self.orbit_catalog()["orbit_source"],
            "count": len(tle_items),
            "catalog": [{"id": sat.id, "name": sat.name, "orbit_plane": sat.orbit_plane, "line1": sat.tle_line1, "line2": sat.tle_line2} for sat in tle_items[:500]],
        }

    def orbit_catalog(self) -> dict:
        constellation = self.scenario.constellation if self.scenario else {}
        source = constellation.get("type", "unknown")
        return {
            "orbit_source": {"type": source, "scenario_path": self.current_scenario_path, "epoch": self.current_time.isoformat() if self.current_time else None},
            "satellite_count": len(self.satellites),
            "satellites": [{"id": sat.id, "name": sat.name, "orbit_plane": sat.orbit_plane, "orbit_record": sat.tle_line1 if sat.tle_line1.startswith("ALT=") else "tle"} for sat in self.satellites[:500]],
            "tle_catalog": {"count": len([sat for sat in self.satellites if sat.tle_line1.startswith("1 ")])},
            "orbital_elements_catalog": {"count": len([sat for sat in self.satellites if sat.tle_line1.startswith("ALT=")])},
        }

    def itu_references(self) -> dict:
        spectrum_refs = {
            "ITU-R SM.328": {"title": "Spectra and bandwidth of emissions", "url": "https://www.itu.int/rec/R-REC-SM.328/en"},
            "ITU-R SM.329": {"title": "Unwanted emissions in the spurious domain", "url": "https://www.itu.int/rec/R-REC-SM.329/en"},
            "ITU-R SM.1138": {"title": "Necessary bandwidth determination", "url": "https://www.itu.int/rec/R-REC-SM.1138/en"},
            "ITU-R F.758": {"title": "System parameters for sharing and compatibility studies", "url": "https://www.itu.int/rec/R-REC-F.758/en"},
        }
        interference_refs = {
            "ITU-R S.465": {"title": "Earth-station antenna reference radiation pattern", "url": "https://www.itu.int/rec/R-REC-S.465/en"},
            "ITU-R S.672": {"title": "Satellite antenna radiation pattern", "url": "https://www.itu.int/rec/R-REC-S.672/en"},
            "ITU-R S.1528": {"title": "Non-GSO satellite antenna radiation patterns", "url": "https://www.itu.int/rec/R-REC-S.1528/en"},
            "ITU-R P.372": {"title": "Radio noise", "url": "https://www.itu.int/rec/R-REC-P.372/en"},
        }
        propagation_refs = {**ITU_REFERENCES, **{f"ITU-R {key}": value for key, value in ITU_REFERENCES.items()}}
        return {
            "standards": {**propagation_refs, **spectrum_refs, **interference_refs},
            "propagation_standards": propagation_refs,
            "spectrum_standards": spectrum_refs,
            "interference_standards": interference_refs,
            "implementation_note": "Engineering-grade approximations for situational analysis; not a regulatory filing engine.",
        }

    def submit_feedback(self, payload: dict) -> dict:
        result = submit_feedback(payload)
        if self.completion:
            result["completion_note"] = "Feedback stored for weak-supervision and future completion-prior tuning."
        return result

    def feedback_samples(self, limit: int = 50) -> dict:
        return list_feedback(limit)

    def _snapshot_for_query(self, payload: dict) -> SituationalSnapshot:
        if payload.get("time_s") is None:
            return self.get_snapshot()
        if not self.current_time or not self.scenario:
            raise RuntimeError("No scenario loaded")
        from datetime import timedelta
        base = self.current_time
        try:
            # The UI sends a fixed scene-time baseline when a timeline replay
            # begins.  This makes t=0 mean "the current scene time" rather
            # than the scenario epoch or a clock that can change mid-replay.
            base_time = payload.get("base_time")
            if base_time:
                origin = datetime.fromisoformat(str(base_time).replace("Z", "+00:00"))
                if origin.tzinfo is None:
                    origin = origin.replace(tzinfo=self.scenario.epoch.tzinfo or timezone.utc)
            else:
                origin = self.scenario.epoch
            self.current_time = origin + timedelta(seconds=float(payload.get("time_s") or 0))
            self._snapshot_cache_key = None
            return self.get_snapshot()
        finally:
            self.current_time = base
            self._snapshot_cache_key = None

    def query_view(self, payload: dict) -> dict:
        view = str(payload.get("view") or payload.get("type") or "snapshot").lower()
        snap = self._snapshot_for_query(payload)
        if view in {"snapshot", "situation", "current"}:
            return snap.model_dump(mode="json")
        if view in {"kpi", "summary"}:
            return {"timestamp": snap.timestamp.isoformat(), "scenario_id": snap.scenario_id, "kpi": snap.kpi, "full_counts": snap.full_counts, "rendered_counts": snap.rendered_counts}
        if view in {"links", "link"}:
            filters = payload.get("filters") or {}
            links = snap.links
            if filters.get("visible") is not None:
                links = [link for link in links if link.visible is bool(filters.get("visible"))]
            if filters.get("risk_level"):
                links = [link for link in links if link.risk_level.value == filters.get("risk_level")]
            return {"timestamp": snap.timestamp.isoformat(), "count": len(links), "links": [link.model_dump(mode="json") for link in links]}
        if view in {"spectrum", "resources"}:
            return filter_spectrum_resources(snap.spectrum_resources, **(payload.get("filters") or {}))
        if view in {"conflicts", "spectrum_conflicts"}:
            conflicts = sorted(snap.spectrum_resources.get("conflicts", []), key=lambda item: item.get("risk_score", 0), reverse=True)
            return {"timestamp": snap.timestamp.isoformat(), "count": len(conflicts), "conflicts": conflicts[: int(payload.get("limit", 240))]}
        if view in {"heatmap", "map"}:
            return {"timestamp": snap.timestamp.isoformat(), "situation_heatmap": snap.situation_heatmap}
        if view in {"risk", "assessment"}:
            if not self.risk:
                raise RuntimeError("No scenario loaded")
            return self.risk.assess_dimensions(snap)
        if view in {"prediction", "forecast"}:
            horizons = payload.get("horizons_s") or [30, 60, 300]
            return self.forecast(ForecastRequest(horizons_s=horizons, link_ids=payload.get("link_ids")))
        if view in {"agent", "agent_status"}:
            return agent_status()
        if view in {"itu", "references", "itu_references"}:
            return self.itu_references()
        if view in {"cognitive", "explain"}:
            return self.cognitive_explain(payload)
        raise ValueError(f"Unsupported query view: {view}")
    def _composite_interference(self, snap: SituationalSnapshot) -> dict:
        active_details = []
        style_counter: Counter[str] = Counter()
        affected_links: dict[str, set[str]] = defaultdict(set)
        affected_freqs: dict[str, set[float]] = defaultdict(set)
        power_by_jammer: dict[str, float] = defaultdict(float)
        meta = {item.get("id"): item for item in snap.jammers}
        for link in snap.links:
            if not link.visible:
                continue
            for detail in link.active_jammers:
                jammer_id = detail.get("id")
                if not jammer_id:
                    continue
                mode = detail.get("mode") or detail.get("style") or meta.get(jammer_id, {}).get("mode") or "unknown"
                style_counter[str(mode)] += 1
                affected_links[jammer_id].add(link.link_id)
                if link.center_freq_hz:
                    affected_freqs[jammer_id].add(link.center_freq_hz)
                rx_power = float(detail.get("rx_power_dbm", -999.0))
                if rx_power > -250:
                    power_by_jammer[jammer_id] += 10 ** (rx_power / 10.0)
                active_details.append({"link_id": link.link_id, **detail})
        ranking = []
        for jammer_id, linear_power in power_by_jammer.items():
            info = meta.get(jammer_id, {})
            ranking.append({
                "jammer_id": jammer_id,
                "name": info.get("name", ""),
                "type": info.get("type") or info.get("source_type"),
                "mode": info.get("mode") or info.get("style"),
                "aggregate_rx_power_dbm": round(10 * math.log10(max(linear_power, 1e-18)), 2),
                "affected_link_count": len(affected_links[jammer_id]),
                "affected_links": sorted(affected_links[jammer_id])[:12],
                "affected_frequency_hz": sorted(affected_freqs[jammer_id])[:8],
            })
        ranking.sort(key=lambda item: (item["affected_link_count"], item["aggregate_rx_power_dbm"]), reverse=True)
        affected_band_count = len({freq for values in affected_freqs.values() for freq in values})
        return {
            "source_count": len(snap.jammers),
            "active_source_count": len(ranking),
            "affected_link_count": len({item["link_id"] for item in active_details}),
            "affected_frequency_count": affected_band_count,
            "style_distribution": dict(style_counter),
            "dominant_sources": ranking[:8],
            "active_details": active_details[:80],
        }

    @staticmethod
    def _risk_explanations(snap: SituationalSnapshot, spectrum_resources: dict) -> list[dict]:
        conflict_by_link: dict[str, list[dict]] = defaultdict(list)
        for conflict in spectrum_resources.get("conflicts", []):
            for link_id in [conflict.get("link_id"), conflict.get("left_link_id"), conflict.get("right_link_id")]:
                if link_id:
                    conflict_by_link[link_id].append(conflict)
        explanations = []
        for link in sorted([item for item in snap.links if item.visible], key=lambda item: item.sinr_db)[:30]:
            reasons = []
            if link.active_jammers:
                top = sorted(link.active_jammers, key=lambda item: item.get("rx_power_dbm", -999), reverse=True)[0]
                reasons.append(f"dominant_jammer:{top.get('id')}:{top.get('mode', '-')}")
            if conflict_by_link.get(link.link_id):
                reasons.append(f"spectrum_conflict:{conflict_by_link[link.link_id][0].get('conflict_type')}")
            if link.physical_consistency and not link.physical_consistency.get("passed", True):
                reasons.append("physical_consistency:" + ",".join(link.physical_consistency.get("violations", [])[:3]))
            if link.availability.get("state") in {"degraded", "outage"}:
                reasons.append(f"availability:{link.availability.get('state')}")
            if reasons:
                explanations.append({
                    "link_id": link.link_id,
                    "risk_level": link.risk_level.value,
                    "sinr_db": round(link.sinr_db, 2),
                    "center_freq_hz": link.center_freq_hz,
                    "reasons": reasons,
                    "active_jammers": link.active_jammers[:3],
                    "conflicts": conflict_by_link.get(link.link_id, [])[:3],
                    "link_budget": link.link_budget,
                    "propagation_loss": link.propagation_loss,
                })
        return explanations

    def _report_export_payload(self, snap: SituationalSnapshot) -> dict:
        forecast = self.forecast(ForecastRequest(horizons_s=[30, 60, 300, 600])) if self.prediction and self.current_time else {"multi_scale": []}
        affected_links = [link for link in snap.links if link.visible and (link.risk_level.value in {"moderate", "severe", "unavailable"} or link.active_jammers)]
        affected_links = sorted(affected_links, key=lambda item: item.sinr_db)[:50]
        return {
            "timestamp": snap.timestamp.isoformat(),
            "scenario_id": snap.scenario_id,
            "summary": snap.kpi,
            **snap.model_dump(mode="json", include={"multiband"}),
            "affected_links": [{
                "link_id": link.link_id,
                "link_type": link.link_type.value,
                "risk_level": link.risk_level.value,
                "sinr_db": round(link.sinr_db, 2),
                "snr_db": round(link.snr_db, 2),
                "inr_db": round(link.inr_db, 2),
                "ber": link.ber,
                "capacity_mbps": link.capacity_mbps,
                "availability": link.availability,
                "center_freq_hz": link.center_freq_hz,
                "active_jammers": link.active_jammers[:3],
            } for link in affected_links],
            "risk_statistics": self.risk.assess_dimensions(snap) if self.risk else {},
            "spectrum_conflict_summary": snap.spectrum_resources.get("summary", {}),
            "top_spectrum_conflicts": snap.spectrum_resources.get("conflict_bins", [])[:12],
            "prediction": forecast,
            "jammer_impact_ranking": snap.kpi.get("composite_interference", {}).get("dominant_sources", []),
            "feedback_summary": self.feedback_samples(5),
        }
    def _enrich_snapshot(self, snap: SituationalSnapshot) -> SituationalSnapshot:
        if not self.scenario:
            return snap
        spectrum_resources = build_spectrum_resource_model(snap, self.scenario)
        composite_interference = self._composite_interference(snap)
        risk_explanations = self._risk_explanations(snap, spectrum_resources)
        spectrum_resources["composite_interference"] = composite_interference
        spectrum_resources["risk_explanations"] = risk_explanations
        snap.spectrum_resources = spectrum_resources
        snap.situation_heatmap = build_situation_heatmap(snap, spectrum_resources)
        snap.situation_heatmap["risk_explanations"] = risk_explanations[:20]
        visible = [link for link in snap.links if link.visible]
        severe = [link for link in visible if link.risk_level.value in ("severe", "unavailable")]
        avg_sinr = sum(link.sinr_db for link in visible) / max(len(visible), 1)
        snap.full_counts = {"satellites": len(self.satellites), "links": len(snap.links), "visible_links": len(visible)}
        snap.rendered_counts = {"satellites": min(len(self.satellites), 300), "links": min(len(snap.links), 240)}
        scope_kpi = snap.kpi if isinstance(snap.kpi, dict) else {}
        snap.kpi = {
            **scope_kpi,
            "satellite_total": len(self.satellites),
            "link_total": len(snap.links),
            "visible_links": len(visible),
            "severe_risk_links": len(severe),
            "average_sinr_db": round(avg_sinr, 2),
            "spectrum_conflicts": spectrum_resources.get("summary", {}).get("conflict_count", 0),
            "composite_interference": composite_interference,
            "risk_explanation_count": len(risk_explanations),
        }
        return snap

    def step(self, delta_sec: int | None = None) -> SituationalSnapshot:
        if not self.scenario or not self.situational or not self.risk:
            raise RuntimeError("No scenario loaded")
        from datetime import timedelta
        self.current_time = self.current_time + timedelta(seconds=delta_sec or self.scenario.time_step_sec)
        snap = self._enrich_snapshot(self._apply_analysis_scope(self.situational.generate(self.current_time)))
        self._history.append(snap)
        self._history = self._history[-500:]
        self._alerts.extend(self.risk.evaluate(snap, predictive=False))
        self._snapshot_cache_key = None
        return snap

    def sync_realtime(self, refresh_sources: bool = False) -> None:
        if not self.scenario:
            raise RuntimeError("No scenario loaded")
        if self.current_mode != DataMode.ONLINE:
            return
        if refresh_sources:
            self.load_scenario(self.current_scenario_path or self.mode_paths[self.current_mode], mode=self.current_mode)
        self.current_time = datetime.now(timezone.utc)

    def get_snapshot(self, sparse: bool = False, obs_rate: float = 0.25, realtime: bool = False, refresh_sources: bool = False) -> SituationalSnapshot:
        if not self.situational or not self.current_time:
            raise RuntimeError("No scenario loaded")
        if realtime:
            self.sync_realtime(refresh_sources=refresh_sources)
        cache_key = (self.current_time.isoformat(), sparse, round(obs_rate, 4), realtime, refresh_sources, json.dumps(self.analysis_scope, sort_keys=True))
        if self._snapshot_cache_key == cache_key and self._snapshot_cache is not None:
            return self._snapshot_cache.model_copy(deep=True)
        snap = self._enrich_snapshot(self._apply_analysis_scope(self.situational.generate(self.current_time)))
        if realtime and self.risk:
            self._alerts = self.risk.evaluate(snap, predictive=False)
        if sparse and snap.spectrum_grid:
            snap = self._enrich_snapshot(self._apply_analysis_scope(self.situational.apply_sparse_observation(snap, obs_rate)))
        self._snapshot_cache_key = cache_key
        self._snapshot_cache = snap.model_copy(deep=True)
        return snap

    def complete_situational(self, req: CompletionRequest) -> SituationalSnapshot:
        snap = self.get_snapshot(sparse=not self.real_observations.has_spectrum(), obs_rate=req.observation_rate)
        if not snap.spectrum_grid:
            return snap
        snap.spectrum_grid = self.completion.complete(snap.spectrum_grid, method=req.method)
        return self._enrich_snapshot(snap)

    def predict(self, req: PredictionRequest) -> dict:
        if not self.prediction or not self.current_time:
            raise RuntimeError("No scenario loaded")
        return self.prediction.predict(self.current_time, req.horizon_sec, self._history, req.link_ids, req.method)

    def forecast(self, req: ForecastRequest) -> dict:
        horizons = [max(30, min(600, int(item))) for item in req.horizons_s]
        multi_scale = [self.predict(PredictionRequest(horizon_sec=h, link_ids=req.link_ids, method=req.method)) for h in horizons]
        high_risk_links = []
        high_risk_frequency_set = set()
        risk_evolution = []
        confidences = []
        for item in multi_scale:
            horizon = item.get("horizon_sec")
            links = item.get("high_risk_links", [])
            high_risk_links.extend({**link, "horizon_sec": horizon} for link in links[:10])
            for freq in item.get("high_risk_frequencies_hz", []):
                high_risk_frequency_set.add(freq)
            predictions = item.get("link_predictions", [])
            if predictions:
                avg_sinr = sum(float(link.get("predicted_sinr_db", 0.0)) for link in predictions) / len(predictions)
                high_count = sum(1 for link in predictions if link.get("predicted_risk_level") in {"moderate", "severe", "unavailable"})
                risk_evolution.append({"horizon_sec": horizon, "average_predicted_sinr_db": round(avg_sinr, 2), "predicted_high_risk_count": high_count})
                confidences.extend(float(link.get("prediction_confidence", 0.0)) for link in predictions)
        high_risk_links = sorted(high_risk_links, key=lambda link: link.get("predicted_sinr_db", 999))[:20]
        current_snap = self.get_snapshot() if self.scenario else None
        high_risk_regions = []
        if current_snap:
            for region in current_snap.situation_heatmap.get("top_regions", [])[:5]:
                high_risk_regions.append({
                    "region": region.get("region"),
                    "max_risk": region.get("max_risk", 0.0),
                    "dominant_jammers": region.get("dominant_jammers", []),
                })
        return {
            "current_time": self.current_time.isoformat() if self.current_time else None,
            "multi_scale": multi_scale,
            "future_high_risk_links": high_risk_links,
            "high_risk_frequency_bands_hz": sorted(high_risk_frequency_set)[:12],
            "high_risk_spatial_regions": high_risk_regions,
            "interference_strength_trend": risk_evolution,
            "link_risk_evolution": risk_evolution,
            "prediction_confidence": {
                "mean": round(sum(confidences) / len(confidences), 3) if confidences else 0.0,
                "min": round(min(confidences), 3) if confidences else 0.0,
                "max": round(max(confidences), 3) if confidences else 0.0,
            },
            "feedback_samples": feedback_count(),
            "method": "orbit_extrapolation+historical_trend",
            "method_requested": req.method,
            "method_used": "+".join(sorted({item.get("method_used", item.get("method", "orbit_extrapolation+historical_trend")) for item in multi_scale})),
            "graph_features": [item.get("graph_features", {}) for item in multi_scale],
            "risk_transition": [item.get("risk_transition", {}) for item in multi_scale],
        }

    def prediction_compare(self) -> dict:
        if len(self._history) < 2:
            return {"samples": [], "mae_sinr_db": 0.0, "note": "Need at least two history snapshots."}
        samples = []
        for prev, current in zip(self._history[-12:-1], self._history[-11:]):
            prev_links = {link.link_id: link for link in prev.links if link.visible}
            for link in current.links:
                old = prev_links.get(link.link_id)
                if old and link.visible:
                    samples.append({"link_id": link.link_id, "from_time": prev.timestamp.isoformat(), "to_time": current.timestamp.isoformat(), "predicted_sinr_db": round(old.sinr_db, 2), "actual_sinr_db": round(link.sinr_db, 2), "abs_error": round(abs(old.sinr_db - link.sinr_db), 2)})
                if len(samples) >= 80:
                    break
        mae = sum(item["abs_error"] for item in samples) / max(len(samples), 1)
        return {"samples": samples, "mae_sinr_db": round(mae, 2)}

    def get_alerts(self, limit: int = 50) -> list[DownstreamAlert]:
        return self._alerts[-limit:]

    def get_satellite_positions(self, realtime: bool = False, at_time: datetime | None = None) -> list[dict]:
        if not self.orbit or not self.current_time:
            return []
        if realtime and at_time is None:
            self.sync_realtime(refresh_sources=False)
        when = at_time or self.current_time
        return [self.orbit.propagate(satellite.id, when) for satellite in self.satellites]

    def get_data_sources(self) -> list[DataSourceInfo]:
        return [item.model_copy(deep=True) for item in self.data_sources]

    def history_events(self) -> dict:
        return {"count": len(self._history), "events": [{"timestamp": snap.timestamp.isoformat(), "scenario_id": snap.scenario_id, "kpi": snap.kpi} for snap in self._history[-100:]]}

    def spectrum_resources(self, **filters) -> dict:
        return filter_spectrum_resources(self.get_snapshot().spectrum_resources, **filters)

    def spectrum_conflicts(self) -> dict:
        conflicts = sorted(self.get_snapshot().spectrum_resources.get("conflicts", []), key=lambda item: item.get("risk_score", 0), reverse=True)
        return {"count": len(conflicts), "conflicts": conflicts[:240]}

    def heatmap(self) -> dict:
        snap = self.get_snapshot()
        return {"timestamp": snap.timestamp.isoformat(), "situation_heatmap": snap.situation_heatmap}

    def configure_analysis_scope(self, req: AnalysisScopeRequest) -> dict:
        self.analysis_scope = req.model_dump(mode="json")
        self._snapshot_cache_key = None
        return {"status": "ok", "analysis_scope": self.analysis_scope, "snapshot": self.get_snapshot().model_dump(mode="json")}

    def capabilities(self) -> dict:
        return {
            "scale": {"tested_scenarios": [50, 500, 1000, 3000], "rendered_satellite_limit": 300, "rendered_link_limit": 240},
            "propagation": ["P.525", "P.676", "P.618", "P.838", "BER", "capacity", "availability", "physical_consistency"],
            "apis": ["/generate_constellation", "/tle/load", "/tle/catalog", "/orbit/load", "/orbit/catalog", "/get_itu_references", "/feedback/submit", "/feedback/list", "/query", "/spectrum/resources", "/spectrum/conflicts", "/heatmap/situation", "/prediction/forecast", "/agent/chat", "/llm/scenario/draft", "/llm/scenario/validate", "/llm/causal/report", "/llm/report", "/research/llm-grounding-benchmark", "/research/pcf-evidence/preview", "/cognitive/explain", "/cognitive/what-if", "/cognitive/recommend", "/export/batch", "/stream/snapshot"],
            "agent": agent_status(),
            "cognitive": {"graph": str(self.cognitive.graph_path), "interfaces": ["/cognitive/explain", "/cognitive/what-if", "/cognitive/recommend", "/llm/causal/report", "/research/llm-grounding-benchmark", "/research/pcf-evidence/preview"], "research_methods": ["pc_mae", "dynamic_graph_trend", "counterfactual_action_search", "llm_evidence_ablation", "pcf_rag_v1"]},
            "feedback": {"samples": feedback_count(), "interfaces": ["/feedback/submit", "/feedback/list"]},
            "orbit_inputs": ["walker", "tle", "orbital_elements"],
        }

    def batch_export(self, start_sec: int = 0, end_sec: int = 3600, step_sec: int = 300) -> dict:
        if not self.current_time:
            raise RuntimeError("No scenario loaded")
        from datetime import timedelta
        base = self.current_time
        items = []
        start = max(0, int(start_sec))
        end = max(start, int(end_sec))
        step = max(1, int(step_sec))
        for offset in range(start, end + 1, step):
            self.current_time = base + timedelta(seconds=offset)
            self._snapshot_cache_key = None
            snap = self.get_snapshot()
            items.append({
                "offset_sec": offset,
                "timestamp": snap.timestamp.isoformat(),
                **snap.model_dump(mode="json", include={"multiband"}),
                "kpi": snap.kpi,
                "risk": {"severe_risk_links": snap.kpi.get("severe_risk_links", 0), "spectrum_conflicts": snap.kpi.get("spectrum_conflicts", 0)},
                "top_conflicts": snap.spectrum_resources.get("conflict_bins", [])[:5],
                "affected_links": self._report_export_payload(snap).get("affected_links", [])[:10],
                "jammer_impact_ranking": snap.kpi.get("composite_interference", {}).get("dominant_sources", [])[:5],
                "risk_explanations": snap.spectrum_resources.get("risk_explanations", [])[:5],
            })
        self.current_time = base
        self._snapshot_cache_key = None
        return {"mode": "offline-batch", "start_sec": start, "end_sec": end, "step_sec": step, "items": items}

    def report_export(self) -> dict:
        snap = self.get_snapshot()
        return self._report_export_payload(snap)

    def cognitive_explain(self, payload: dict | None = None) -> dict:
        if not self.scenario:
            raise RuntimeError("No scenario loaded")
        return self.cognitive.explain(self.get_snapshot(), payload or {})

    def cognitive_what_if(self, payload: dict | None = None) -> dict:
        if not self.scenario:
            raise RuntimeError("No scenario loaded")
        forecast = self.forecast(ForecastRequest(horizons_s=[30, 60, 300, 600]))
        return self.cognitive.what_if(self.get_snapshot(), forecast, payload or {})

    def cognitive_recommend(self, payload: dict | None = None) -> dict:
        if not self.scenario:
            raise RuntimeError("No scenario loaded")
        forecast = self.forecast(ForecastRequest(horizons_s=[30, 60, 300, 600]))
        return self.cognitive.recommend(self.get_snapshot(), forecast, payload or {})

    def _agent_tool_context(self, question: str) -> dict:
        """Collect deterministic service outputs for the explanation agent."""
        if not self.scenario:
            return {}
        text = (question or "").lower()
        wants_forecast = any(token in text for token in ["预测", "趋势", "forecast", "future", "未来", "30", "60", "300", "600"])
        wants_spectrum = any(token in text for token in ["频", "冲突", "spectrum", "conflict", "资源"])
        wants_report = any(token in text for token in ["报告", "总结", "实验", "report", "summary", "导出"])
        wants_downstream = any(token in text for token in ["下游", "告警", "payload", "alert", "处置", "建议"])
        wants_risk = any(token in text for token in ["风险", "risk", "降级", "为什么", "原因"])
        wants_what_if = any(token in text for token in ["what-if", "what if", "counterfactual", "假设", "如果", "推演"])
        wants_recommend = any(token in text for token in ["recommend", "advice", "建议", "规避", "决策"])
        context: dict = {}
        snap = self.get_snapshot()
        if wants_risk and self.risk:
            context["risk_assessment"] = self.risk.assess_dimensions(snap)
        if wants_forecast and self.prediction and self.current_time:
            context["forecast"] = self.forecast(ForecastRequest(horizons_s=[30, 60, 300, 600]))
        if wants_spectrum:
            context["spectrum_conflicts"] = self.spectrum_conflicts()
        if wants_report:
            context["report"] = self.report_export()
        if wants_downstream:
            context["downstream_payload"] = self.export_downstream_payload()
        if wants_risk:
            context["cognitive_explain"] = self.cognitive_explain({})
        if wants_what_if:
            context["cognitive_what_if"] = self.cognitive_what_if({"frequency_shift_hz": 200e6})
        if wants_recommend:
            context["cognitive_recommend"] = self.cognitive_recommend({})
        if not context and self.risk:
            context["risk_assessment"] = self.risk.assess_dimensions(snap)
        return context

    def agent_chat(self, req: AgentChatRequest) -> dict:
        snap = self.get_snapshot() if req.include_context and self.scenario else None
        tool_context = self._agent_tool_context(req.question) if req.include_context and self.scenario else {}
        return chat_with_agent(req.question, snapshot=snap, history=req.history, tool_context=tool_context)

    def llm_scenario_draft(self, prompt: str, allow_online_llm: bool = True) -> dict:
        if not self.scenario:
            raise RuntimeError("No scenario loaded")
        return nl2scene_service.draft(prompt, self.scenario, allow_online_llm=allow_online_llm)

    def llm_scenario_validate(self, draft: dict) -> dict:
        return nl2scene_service.validate(draft)

    def confirm_llm_scenario_draft(self, draft: dict, *, confirmed: bool = False, provenance: dict | None = None) -> dict:
        """Persist and load a reviewed NL2Scene draft only after explicit user confirmation."""
        if not confirmed:
            raise RuntimeError("Explicit user confirmation is required before loading a scenario draft")
        validation = nl2scene_service.validate(draft)
        if not validation.get("ready_for_confirmation"):
            raise RuntimeError("Scenario draft is not valid and cannot be loaded")
        scenario = ScenarioConfig(**draft)
        data = scenario.model_dump(mode="json")
        supplied = provenance or {}
        origin = {
            "kind": "nl2scene_confirmed_draft",
            "label": "自然语言场景草案（人工确认）",
            "request_text": str(supplied.get("request_text") or "")[:500],
            "generation_method": "controlled_nl2scene_compiler",
            "llm_review_mode": "online_llm" if supplied.get("llm_mode") == "online" else "local_rules",
            "provider": str(supplied.get("provider") or "local-rules")[:100],
            "model": str(supplied.get("model") or "local-rules")[:160],
            "fallback_used": bool(supplied.get("fallback_used", True)),
            "confirmed_at": datetime.now(timezone.utc).isoformat(),
        }
        data["external_sources"] = {**(data.get("external_sources") or {}), "creation_provenance": origin}
        data["scenario_id"] = f"{scenario.scenario_id}_confirmed_{uuid4().hex[:8]}"
        data["name"] = f"{scenario.name}（已确认草案）"
        result = self._load_generated_scenario(f"llm_confirmed_{uuid4().hex[:12]}.json", data)
        return {
            **result,
            "confirmation": {
                "confirmed": True,
                "validation_status": validation.get("status"),
                "loaded_from": "nl2scene_draft",
                "automatic_load": False,
            },
        }

    def list_scenario_library(self) -> list[dict]:
        """Return only server-owned scenario files that may safely be selected by the UI."""
        current_path = Path(self.current_scenario_path).resolve() if self.current_scenario_path else None
        current_id = self.scenario.scenario_id if self.scenario else None
        records: list[dict] = []
        for source, directory, label in [
            ("builtin", settings.data_dir / "scenarios", "系统场景"),
            ("generated", settings.data_dir / "generated", "已确认草案"),
        ]:
            if not directory.exists():
                continue
            for path in sorted(directory.glob("*.json")):
                try:
                    payload = json.loads(path.read_text(encoding="utf-8-sig"))
                    scenario = ScenarioConfig(**{**payload, "epoch": datetime.fromisoformat(payload["epoch"].replace("Z", "+00:00")) if isinstance(payload.get("epoch"), str) else payload.get("epoch")})
                    constellation = scenario.constellation or {}
                    provenance = (payload.get("external_sources") or {}).get("creation_provenance") or {}
                    is_current = (current_path is not None and path.resolve() == current_path) or scenario.scenario_id == current_id
                    records.append({
                        "library_key": f"{source}:{path.name}",
                        "source": source,
                        "source_label": label,
                        "name": scenario.name,
                        "scenario_id": scenario.scenario_id,
                        "satellite_count": (len(constellation.get("records") or constellation.get("orbital_elements")
                                                or constellation.get("custom_orbits") or [])
                                            if constellation.get("type") == "orbital_elements" else
                                            int(constellation.get("planes", 0)) * int(constellation.get("sats_per_plane", 0))),
                        "ground_station_count": len(scenario.ground_stations),
                        **({
                            "civil_carrier_count": len(scenario.civil_coexistence.emissions),
                            "civil_band_count": len({s.channel.band.band_id for s in scenario.civil_coexistence.emissions}),
                        } if scenario.civil_coexistence else {}),
                        "jammer_count": len(scenario.jammers),
                        "origin_label": provenance.get("label") or label,
                        "request_text": provenance.get("request_text") or "",
                        "generation_method": provenance.get("generation_method") or "system_preconfigured",
                        "llm_review_mode": provenance.get("llm_review_mode") or "not_applicable",
                        "provider": provenance.get("provider") or "",
                        "model": provenance.get("model") or "",
                        "confirmed_at": provenance.get("confirmed_at") or "",
                        "is_current": is_current,
                    })
                except (OSError, ValueError, KeyError, TypeError):
                    continue
        return sorted(records, key=lambda item: (not item["is_current"], item["source"] != "builtin", item["name"]))

    def load_scenario_from_library(self, library_key: str) -> dict:
        record = next((item for item in self.list_scenario_library() if item["library_key"] == library_key), None)
        if not record:
            raise RuntimeError("Scenario is not available in the approved scenario library")
        source, filename = library_key.split(":", 1)
        directory = settings.data_dir / ("scenarios" if source == "builtin" else "generated")
        scenario = self.load_scenario(directory / filename)
        return {
            "status": "ok",
            "scenario_id": scenario.scenario_id,
            "name": scenario.name,
            "library_key": library_key,
            "source": record["source"],
            "data_sources": [item.model_dump(mode="json") for item in self.get_data_sources()],
        }

    def llm_causal_report(self, payload: dict | None = None) -> dict:
        if not self.scenario:
            raise RuntimeError("No scenario loaded")
        payload = payload or {}
        time_window_s = int(payload.get("time_window_s", 300))
        forecast = self.forecast(ForecastRequest(horizons_s=[30, 60, max(60, time_window_s)]))
        return self.cognitive.causal_report(self.get_snapshot(), forecast, payload)

    def llm_report(self, payload: dict | None = None) -> dict:
        if not self.scenario:
            raise RuntimeError("No scenario loaded")
        payload = payload or {}
        focus = str(payload.get("focus") or "current_situation")
        if focus not in {"current_situation", "selected_link"}:
            raise RuntimeError("Unsupported report focus; use current_situation or selected_link")
        link_id = payload.get("link_id")
        if focus == "selected_link" and not link_id:
            raise RuntimeError("link_id is required when focus=selected_link")

        raw_report = self.report_export()
        snapshot = self.get_snapshot()
        selected = next((link for link in snapshot.links if link.link_id == link_id), None) if link_id else None
        if focus == "selected_link" and selected is None:
            raise RuntimeError(f"Unknown link_id: {link_id}")
        causal_payload = {"link_id": link_id, "include_llm_narrative": False} if link_id else {"include_llm_narrative": False}
        attribution = self.llm_causal_report(causal_payload)
        affected_links = raw_report.get("affected_links", [])
        if selected is not None:
            selected_payload = {
                "link_id": selected.link_id,
                "link_type": selected.link_type.value,
                "risk_level": selected.risk_level.value,
                "sinr_db": round(selected.sinr_db, 2),
                "center_freq_hz": selected.center_freq_hz,
                "active_jammers": selected.active_jammers[:3],
            }
            affected_links = [selected_payload]
        priority_ids = [item.get("link_id") for item in affected_links[:5] if item.get("link_id")]
        jammer_ids = sorted({item.get("id") for link in affected_links for item in link.get("active_jammers", []) if item.get("id")})
        conflict_summary = raw_report.get("spectrum_conflict_summary", {})
        prediction = raw_report.get("prediction", {})
        deterministic_recommendations = [
            "优先复核最低 SINR 链路及其链路预算。",
            "频率或功率调整必须提交下游频谱/链路管控模块确认。",
        ]
        structured_report = {
            "scene_time": {"scenario_id": raw_report.get("scenario_id"), "timestamp": raw_report.get("timestamp")},
            "risk_summary": raw_report.get("summary", {}),
            "affected_links": affected_links[:10],
            "spectrum_conflicts": {"summary": conflict_summary, "top_items": raw_report.get("top_spectrum_conflicts", [])[:8]},
            "attribution": {
                "status": attribution.get("status"),
                "method": attribution.get("method"),
                "target": attribution.get("target", {}),
                "contributions": attribution.get("contributions", [])[:6],
            },
            "prediction_trend": prediction.get("link_risk_evolution", []),
            "recommendations": deterministic_recommendations,
            "limitations": [
                "证据归因为原型方法，不代表统计因果证明。",
                "报告仅用于解释和决策支撑，不直接执行控制动作。",
                "在线模型不可用时自动使用确定性本地摘要。",
            ],
            "claims": [
                {"kind": "model_fact", "text": f"当前重点链路 {len(affected_links)} 条。", "source_ids": priority_ids},
                {"kind": "model_fact", "text": f"当前频谱冲突 {conflict_summary.get('conflict_count', 0)} 项。", "source_ids": [raw_report.get("scenario_id")]},
                {"kind": "rule_inference", "text": attribution.get("answer", "当前无可用归因。"), "source_ids": [attribution.get("target", {}).get("link_id"), *jammer_ids]},
            ],
        }
        fallback = (
            f"当前场景 {raw_report.get('scenario_id')}：重点链路 {len(affected_links)} 条，"
            f"频谱冲突 {conflict_summary.get('conflict_count', 0)} 项。"
            "建议优先复核最低 SINR 链路、主导干扰源和预测窗口中的风险演化。"
        )
        gateway = LLMGateway()
        common = {
            "fallback_answer": fallback,
            "evidence": [
                {"type": "report_export", "scenario_id": raw_report.get("scenario_id"), "link_ids": priority_ids},
                {"type": "evidence_attribution", "target": attribution.get("target", {}), "jammer_ids": jammer_ids},
                {"type": "prediction", "horizons_s": [item.get("horizon_sec") for item in prediction.get("link_risk_evolution", [])]},
            ],
            "recommendations": ["报告仅作为决策支撑，处置动作需由外部频谱/链路管控确认。"],
            "guardrails": {"deterministic_sources": ["RiskEngine", "PredictionEngine", "CognitiveEngine", "ReportExport"], "narrative_cannot_add_facts": True},
            "feature_name": "situational_report",
            "report": structured_report,
            "causal": attribution,
        }
        include_narrative = bool(payload.get("include_llm_narrative", True))
        if include_narrative:
            response = gateway.chat(
                [
                    {"role": "system", "content": "你是电磁态势报告助手。只能复述结构化报告中的事实，必须区分模型事实、规则推断和表述，不得新增任何实体或数值。"},
                    {"role": "user", "content": json.dumps({"focus": focus, "report": structured_report}, ensure_ascii=False, default=str)[:7000]},
                ],
                **common,
            )
        else:
            response = gateway.fallback_response(fallback, **{key: value for key, value in common.items() if key != "fallback_answer"})
        return {**response, "status": "ok", "focus": focus, "narrative_generated": include_narrative and not response.get("fallback_used", True)}

    def llm_grounding_benchmark(self, req: LLMResearchBenchmarkRequest) -> dict:
        """Run a non-controlling LLM evidence ablation on the current snapshot."""
        if not self.scenario:
            raise RuntimeError("No scenario loaded")
        snapshot = self.get_snapshot()
        explanation = self.cognitive.explain(snapshot, {})
        causal = self.llm_causal_report({"include_llm_narrative": False})
        report = self.llm_report({"focus": "current_situation", "include_llm_narrative": False})["report"]
        artifact_dir = settings.data_dir / "experiments" / "llm_grounding" if req.persist_artifact else None
        return run_grounding_benchmark(
            snapshot=snapshot,
            explanation=explanation,
            causal=causal,
            report=report,
            question=req.question,
            variants=req.variants,
            repetitions=req.repetitions,
            allow_online_llm=req.allow_online_llm,
            token_budget=req.token_budget,
            bootstrap_samples=req.bootstrap_samples,
            seed=req.seed,
            require_fixed_model=req.require_fixed_model,
            allow_dynamic_router=req.allow_dynamic_router,
            artifact_dir=artifact_dir,
        )

    def pcf_evidence_preview(self, req: PCFEvidencePreviewRequest) -> dict:
        """Return the full evidence graph and deterministic minimal-evidence trace."""
        if not self.scenario:
            raise RuntimeError("No scenario loaded")
        snapshot = self.get_snapshot()
        scope = {"link_id": req.link_id} if req.link_id else {}
        explanation = self.cognitive.explain(snapshot, scope)
        causal = self.llm_causal_report({**scope, "include_llm_narrative": False})
        report_payload = {
            "focus": "selected_link" if req.link_id else "current_situation",
            "include_llm_narrative": False,
            **scope,
        }
        report = self.llm_report(report_payload)["report"]
        graph = build_evidence_graph(snapshot, explanation, causal, report, req.question)
        selection = select_minimal_evidence(graph, req.token_budget)
        return {
            "status": "ok",
            "method": "pcf_rag_v1",
            "scenario_id": snapshot.scenario_id,
            "timestamp": snapshot.timestamp.isoformat(),
            "question": req.question,
            "requested_link_id": req.link_id,
            "target_link_id": graph.get("target_link_id"),
            "evidence_graph": graph,
            "selection": selection,
        }

    def export_downstream_payload(self) -> dict:
        snap = self.get_snapshot()
        high_risk = [link for link in snap.links if link.risk_level.value in ("severe", "unavailable")]
        return {
            "timestamp": snap.timestamp.isoformat(),
            "link_assessments": [{"link_id": link.link_id, "risk_level": link.risk_level.value, "sinr_db": link.sinr_db, "recommended_freq_hz": link.center_freq_hz + 200e6 if link.center_freq_hz else None, "prediction_confidence": link.confidence} for link in high_risk[:20]],
            "alerts": [alert.model_dump(mode="json") for alert in self.get_alerts(10)],
            "data_sources": [item.model_dump(mode="json") for item in self.get_data_sources()],
            "spectrum_summary": snap.spectrum_resources.get("summary", {}),
        }


sim_manager = SimulationManager()
