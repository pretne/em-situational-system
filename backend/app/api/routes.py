"""REST API routes."""

from __future__ import annotations

import asyncio
import json
from typing import AsyncGenerator

from fastapi import APIRouter, Body, HTTPException, Query
from fastapi.responses import FileResponse, StreamingResponse
from sse_starlette.sse import EventSourceResponse

from app.models.schemas import (
    AgentChatRequest,
    AnalysisScopeRequest,
    CompletionRequest,
    ExperimentConfig,
    ForecastRequest,
    ImportScenarioRequest,
    LLMCausalReportRequest,
    LLMReportRequest,
    LLMResearchBenchmarkRequest,
    PCFEvidencePreviewRequest,
    LLMScenarioConfirmRequest,
    LLMScenarioDraftRequest,
    LLMScenarioValidateRequest,
    PredictionRequest,
    ScenarioLibraryLoadRequest,
    ScenarioModeRequest,
)
from app.services.agent import agent_status
from app.services.experiments import experiment_service
from app.services.scenario_manager import sim_manager
from app.services.multiband_study import MultiBandStudy

router = APIRouter(prefix="/api/v1")
compat_router = APIRouter(tags=["inter-compatible"])


def _snapshot_json(**kwargs) -> dict:
    return sim_manager.get_snapshot(**kwargs).model_dump(mode="json")


def _simulation_time_s(snapshot: dict) -> float:
    if not sim_manager.scenario:
        return 0.0
    current = snapshot.get("timestamp")
    if not current:
        return 0.0
    from datetime import datetime

    current_dt = datetime.fromisoformat(str(current).replace("Z", "+00:00"))
    epoch = sim_manager.scenario.epoch
    if epoch.tzinfo is None and current_dt.tzinfo is not None:
        epoch = epoch.replace(tzinfo=current_dt.tzinfo)
    if epoch.tzinfo is not None and current_dt.tzinfo is None:
        current_dt = current_dt.replace(tzinfo=epoch.tzinfo)
    return max(0.0, (current_dt - epoch).total_seconds())


def _time_axis(snapshot: dict, step_s: int | None = None) -> dict:
    elapsed = _simulation_time_s(snapshot)
    scenario_step = sim_manager.scenario.time_step_sec if sim_manager.scenario else 5
    return {
        "time_s": elapsed,
        "step_s": step_s or scenario_step,
        "duration_s": sim_manager.scenario.simulation_duration_sec if sim_manager.scenario else 0,
        "timestamp": snapshot.get("timestamp"),
    }


def _sinr_records(snapshot: dict) -> list[dict]:
    records = []
    for link in snapshot.get("links", []):
        records.append({
            "link_id": link.get("link_id"),
            "type": link.get("link_type"),
            "src": link.get("source_id"),
            "dst": link.get("target_id"),
            "visible": link.get("visible"),
            "frequency_ghz": round((link.get("center_freq_hz") or 0) / 1e9, 6),
            "bandwidth_mhz": round((link.get("bandwidth_hz") or 0) / 1e6, 6),
            "signal_dbm": link.get("rx_power_dbm"),
            "interference_dbm": link.get("interference_power_dbm"),
            "noise_dbm": link.get("noise_power_dbm"),
            "snr_db": link.get("snr_db"),
            "sinr_db": link.get("sinr_db"),
            "inr_db": link.get("inr_db"),
            "risk_level": link.get("risk_level"),
            "performance_metrics": link.get("performance_metrics", {}),
            "availability": link.get("availability", {}),
            "active_jammers": link.get("active_jammers", []),
        })
    return records


def _inter_snapshot_payload(snapshot: dict, step_s: int | None = None) -> dict:
    links = snapshot.get("links", [])
    visible = [link for link in links if link.get("visible")]
    from datetime import datetime

    snapshot_time = datetime.fromisoformat(str(snapshot["timestamp"]).replace("Z", "+00:00"))
    risk_dimensions = sim_manager.risk.assess_dimensions(sim_manager.get_snapshot()) if sim_manager.risk else {}
    forecast = sim_manager.forecast(ForecastRequest(horizons_s=[30, 60, 300, 600]))
    return {
        "simulation_time_s": _simulation_time_s(snapshot),
        "time_axis": _time_axis(snapshot, step_s=step_s),
        "scenario_id": snapshot.get("scenario_id"),
        "orbit_source": sim_manager.orbit_catalog().get("orbit_source"),
        "analysis_scope": sim_manager.analysis_scope,
        "kpi": snapshot.get("kpi", {}),
        "full_counts": snapshot.get("full_counts", {}),
        "rendered_counts": snapshot.get("rendered_counts", {}),
        # The snapshot query restores the live clock after generating the
        # target state, so propagate explicitly at the snapshot timestamp.
        "satellites": sim_manager.get_satellite_positions(at_time=snapshot_time),
        "links": links,
        "interference": snapshot.get("jammers", []),
        "composite_interference": snapshot.get("kpi", {}).get("composite_interference", {
            "source_count": len(snapshot.get("jammers", [])),
            "summary": "Aggregated from em situational jammer sources.",
        }),
        "sinr": _sinr_records(snapshot),
        "risk": {"dimensions": risk_dimensions, "top_links": sorted(visible, key=lambda item: item.get("sinr_db", 999))[:10]},
        "spectrum": snapshot.get("spectrum_grid"),
        **({"multiband": snapshot["multiband"]} if snapshot.get("multiband") is not None else {}),
        "spectrum_resources": snapshot.get("spectrum_resources", {}),
        "situation_heatmap": snapshot.get("situation_heatmap", {}),
        "prediction": forecast,
        "capabilities": sim_manager.capabilities(),
    }

@router.post("/generate_constellation")
def generate_constellation(payload: dict = Body(default={})):
    try:
        return sim_manager.generate_constellation(payload)
    except Exception as exc:
        raise HTTPException(400, str(exc))


@router.post("/tle/load")
def load_tle(payload: dict = Body(default={})):
    try:
        return sim_manager.load_tle_catalog(payload)
    except Exception as exc:
        raise HTTPException(400, str(exc))


@router.get("/tle/catalog")
def tle_catalog():
    return sim_manager.tle_catalog()


@router.post("/orbit/load")
def load_orbit_elements(payload: dict = Body(default={})):
    try:
        return sim_manager.load_orbital_elements(payload)
    except Exception as exc:
        raise HTTPException(400, str(exc))


@router.get("/orbit/catalog")
def orbit_catalog():
    return sim_manager.orbit_catalog()


@router.get("/get_itu_references")
def get_itu_references():
    return sim_manager.itu_references()


@router.post("/feedback/submit")
def feedback_submit(payload: dict = Body(default={})):
    return sim_manager.submit_feedback(payload)


@router.get("/feedback/list")
def feedback_list(limit: int = Query(default=50, ge=1, le=500)):
    return sim_manager.feedback_samples(limit)


@router.post("/query")
def query(payload: dict = Body(default={})):
    try:
        return sim_manager.query_view(payload)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))


@router.post("/scenario/load")
def load_scenario(req: ImportScenarioRequest):
    try:
        scenario = sim_manager.load_scenario(req.path)
        return {"status": "ok", "scenario_id": scenario.scenario_id, "name": scenario.name, "data_sources": [item.model_dump(mode="json") for item in sim_manager.get_data_sources()]}
    except FileNotFoundError:
        raise HTTPException(404, f"Scenario not found: {req.path}")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except Exception as exc:
        raise HTTPException(500, str(exc))


@router.get("/scenarios/library")
def scenario_library():
    return {"items": sim_manager.list_scenario_library()}


@router.post("/scenarios/library/load")
def load_scenario_from_library(req: ScenarioLibraryLoadRequest):
    try:
        return sim_manager.load_scenario_from_library(req.library_key)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))


@router.get("/scenario/current")
def current_scenario():
    if not sim_manager.scenario:
        raise HTTPException(400, "No scenario loaded")
    return sim_manager.scenario.model_dump(mode="json")


@router.get("/scenario/multiband-study")
def current_multiband_study() -> MultiBandStudy:
    """Copy the configured interval for isolated replay, leaving the live clock untouched."""
    scenario = sim_manager.scenario
    if not scenario or not scenario.civil_coexistence or not sim_manager.orbit:
        raise HTTPException(409, "当前 EM 场景未配置多频段任务，请先从场景库载入民用频谱共存场景。")
    if scenario.time_step_sec <= 0 or scenario.simulation_duration_sec < 0:
        raise HTTPException(422, "场景时长或采样间隔无效。")
    return MultiBandStudy(
        epoch=sim_manager.orbit.epoch, step_sec=scenario.time_step_sec,
        steps=scenario.simulation_duration_sec // scenario.time_step_sec + 1,
        satellites=tuple(sim_manager.satellites), stations=tuple(scenario.ground_stations),
        scenario=scenario.civil_coexistence,
    )


@router.get("/scenario/data-sources")
def scenario_data_sources():
    return [item.model_dump(mode="json") for item in sim_manager.get_data_sources()]


@router.get("/scenario/mode")
def get_scenario_mode():
    return sim_manager.get_mode_status().model_dump(mode="json")


@router.post("/scenario/mode")
def set_scenario_mode(req: ScenarioModeRequest):
    try:
        return sim_manager.set_mode(req.mode).model_dump(mode="json")
    except FileNotFoundError as exc:
        raise HTTPException(404, f"Scenario not found: {exc}")
    except Exception as exc:
        raise HTTPException(500, str(exc))


@router.post("/simulation/step")
def simulation_step(delta_sec: int | None = None):
    try:
        return sim_manager.step(delta_sec).model_dump(mode="json")
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))


@router.get("/situational/current")
def situational_current(sparse: bool = False, observation_rate: float = 0.25, realtime: bool = False, refresh_sources: bool = False):
    try:
        return sim_manager.get_snapshot(sparse=sparse, obs_rate=observation_rate, realtime=realtime, refresh_sources=refresh_sources).model_dump(mode="json")
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))


@router.post("/situational/complete")
def situational_complete(req: CompletionRequest):
    try:
        return sim_manager.complete_situational(req).model_dump(mode="json")
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))


@router.post("/situational/predict")
def situational_predict(req: PredictionRequest):
    try:
        return sim_manager.predict(req)
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))


@router.post("/prediction/forecast")
def prediction_forecast(req: ForecastRequest):
    try:
        return sim_manager.forecast(req)
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))


@router.get("/prediction/compare")
def prediction_compare():
    return sim_manager.prediction_compare()


@router.get("/history")
def history():
    return sim_manager.history_events()


@router.get("/alerts")
def get_alerts(limit: int = 50):
    return [alert.model_dump(mode="json") for alert in sim_manager.get_alerts(limit)]


@router.get("/risk/assessment")
def risk_assessment():
    if not sim_manager.risk:
        raise HTTPException(400, "No scenario loaded")
    return sim_manager.risk.assess_dimensions(sim_manager.get_snapshot())


@router.get("/constellation/positions")
def constellation_positions(realtime: bool = False):
    return sim_manager.get_satellite_positions(realtime=realtime)


@router.get("/spectrum/resources")
def spectrum_resources(
    link_type: str | None = Query(default=None),
    freq_min_hz: float | None = Query(default=None),
    freq_max_hz: float | None = Query(default=None),
    node: str | None = Query(default=None),
    region: str | None = Query(default=None),
    risk_min: float | None = Query(default=None, ge=0, le=100),
):
    try:
        return sim_manager.spectrum_resources(link_type=link_type, freq_min_hz=freq_min_hz, freq_max_hz=freq_max_hz, node=node, region=region, risk_min=risk_min)
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))


@router.get("/spectrum/conflicts")
def spectrum_conflicts():
    try:
        return sim_manager.spectrum_conflicts()
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))


@router.get("/heatmap/situation")
def heatmap_situation():
    try:
        return sim_manager.heatmap()
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))


@router.post("/analysis/scope")
def analysis_scope(req: AnalysisScopeRequest):
    try:
        return sim_manager.configure_analysis_scope(req)
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))



@router.post("/cognitive/explain")
def cognitive_explain(payload: dict = Body(default={})):
    try:
        return sim_manager.cognitive_explain(payload)
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))


@router.post("/cognitive/what-if")
def cognitive_what_if(payload: dict = Body(default={})):
    try:
        return sim_manager.cognitive_what_if(payload)
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))


@router.post("/cognitive/recommend")
def cognitive_recommend(payload: dict = Body(default={})):
    try:
        return sim_manager.cognitive_recommend(payload)
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))

@router.post("/llm/scenario/draft")
def llm_scenario_draft(req: LLMScenarioDraftRequest):
    try:
        return sim_manager.llm_scenario_draft(req.prompt, allow_online_llm=req.allow_online_llm)
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))


@router.post("/llm/scenario/validate")
def llm_scenario_validate(req: LLMScenarioValidateRequest):
    try:
        return sim_manager.llm_scenario_validate(req.draft)
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))


@router.post("/llm/scenario/confirm")
def llm_scenario_confirm(req: LLMScenarioConfirmRequest):
    try:
        return sim_manager.confirm_llm_scenario_draft(req.draft, confirmed=req.confirmed, provenance=req.provenance)
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))


@router.post("/llm/causal/report")
def llm_causal_report(req: LLMCausalReportRequest):
    try:
        return sim_manager.llm_causal_report(req.model_dump(mode="json"))
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))


@router.post("/llm/report")
def llm_report(req: LLMReportRequest):
    try:
        return sim_manager.llm_report(req.model_dump(mode="json"))
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))


@router.post("/research/llm-grounding-benchmark")
def llm_grounding_benchmark(req: LLMResearchBenchmarkRequest):
    try:
        return sim_manager.llm_grounding_benchmark(req)
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(400, str(exc))


@router.post("/research/pcf-evidence/preview")
def pcf_evidence_preview(req: PCFEvidencePreviewRequest):
    try:
        return sim_manager.pcf_evidence_preview(req)
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(400, str(exc))

@router.get("/capabilities")
def capabilities():
    return sim_manager.capabilities()


@router.get("/export/batch")
def export_batch(start_sec: int = Query(default=0, ge=0), end_sec: int = Query(default=3600, ge=0), step_sec: int = Query(default=300, ge=1)):
    try:
        return sim_manager.batch_export(start_sec=start_sec, end_sec=end_sec, step_sec=step_sec)
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))


@router.get("/export/report")
def export_report():
    try:
        return sim_manager.report_export()
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))


@router.get("/agent/status")
def get_agent_status():
    return agent_status()


@router.post("/agent/chat")
def agent_chat(req: AgentChatRequest):
    try:
        return sim_manager.agent_chat(req)
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))


@router.get("/downstream/payload")
def downstream_payload():
    try:
        return sim_manager.export_downstream_payload()
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))


@router.get("/completion/compare")
def completion_compare(observation_rate: float = 0.25, methods: str = "kriging,idw,knn,mae,pc_mae"):
    if not sim_manager.situational or not sim_manager.completion:
        raise HTTPException(400, "No scenario loaded")
    snap = sim_manager.get_snapshot()
    if not snap.spectrum_grid:
        raise HTTPException(400, "No spectrum grid")
    method_tuple = tuple(item.strip() for item in methods.split(",") if item.strip())
    return sim_manager.completion.benchmark_methods(snap.spectrum_grid, observation_rate=observation_rate, methods=method_tuple)


@router.post("/experiments")
def create_experiment(config: ExperimentConfig):
    return experiment_service.create_experiment(config).model_dump(mode="json")


@router.get("/experiments")
def list_experiments():
    return [run.model_dump(mode="json") for run in experiment_service.list_experiments()]


@router.delete("/experiments")
def clear_experiments():
    return experiment_service.clear_experiments()


@router.get("/experiments/{experiment_id}")
def get_experiment(experiment_id: str):
    try:
        return experiment_service.get_experiment(experiment_id).model_dump(mode="json")
    except KeyError:
        raise HTTPException(404, f"Experiment not found: {experiment_id}")


@router.delete("/experiments/{experiment_id}")
def delete_experiment(experiment_id: str):
    try:
        return experiment_service.delete_experiment(experiment_id)
    except KeyError:
        raise HTTPException(404, f"Experiment not found: {experiment_id}")


@router.get("/experiments/{experiment_id}/progress")
def get_experiment_progress(experiment_id: str):
    try:
        return experiment_service.get_progress(experiment_id)
    except KeyError:
        raise HTTPException(404, f"Experiment not found: {experiment_id}")


@router.post("/experiments/{experiment_id}/run")
def run_experiment(experiment_id: str):
    try:
        return experiment_service.run_experiment(experiment_id).model_dump(mode="json")
    except KeyError:
        raise HTTPException(404, f"Experiment not found: {experiment_id}")
    except Exception as exc:
        raise HTTPException(500, str(exc))


@router.post("/experiments/{experiment_id}/export")
def export_experiment(experiment_id: str, format: str = "json"):
    try:
        return experiment_service.export_experiment(experiment_id, format).model_dump(mode="json")
    except KeyError:
        raise HTTPException(404, f"Experiment not found: {experiment_id}")
    except Exception as exc:
        raise HTTPException(500, str(exc))


@router.get("/experiments/{experiment_id}/cases/{case_id}/replay")
def replay_experiment_case(experiment_id: str, case_id: str):
    try:
        return experiment_service.replay_case(experiment_id, case_id)
    except KeyError as exc:
        raise HTTPException(404, f"Replay resource not found: {exc}")


@router.get("/experiments/{experiment_id}/artifacts/{artifact_name}")
def download_experiment_artifact(experiment_id: str, artifact_name: str):
    try:
        return FileResponse(experiment_service.artifact_path(experiment_id, artifact_name))
    except KeyError:
        raise HTTPException(404, f"Experiment not found: {experiment_id}")
    except FileNotFoundError:
        raise HTTPException(404, f"Artifact not found: {artifact_name}")


async def _alert_stream() -> AsyncGenerator[dict, None]:
    last_count = 0
    while True:
        alerts = sim_manager.get_alerts(100)
        if len(alerts) > last_count:
            for alert in alerts[last_count:]:
                yield {"event": "alert", "data": json.dumps(alert.model_dump(mode="json"))}
            last_count = len(alerts)
        if sim_manager.current_time:
            yield {"event": "heartbeat", "data": json.dumps({"time": sim_manager.current_time.isoformat()})}
        await asyncio.sleep(2)


@router.get("/stream/alerts")
async def stream_alerts():
    return EventSourceResponse(_alert_stream())


@router.get("/stream/snapshot")
async def stream_snapshot(interval_s: float = Query(default=2.0, ge=0.5, le=30.0)):
    async def event_stream():
        while True:
            snap = sim_manager.get_snapshot()
            compact = {"timestamp": snap.timestamp.isoformat(), "kpi": snap.kpi, "top_conflicts": snap.spectrum_resources.get("conflict_bins", [])[:5], "heatmap": snap.situation_heatmap.get("summary", {})}
            yield f"data: {json.dumps(compact, ensure_ascii=False)}\n\n"
            await asyncio.sleep(interval_s)
    return StreamingResponse(event_stream(), media_type="text/event-stream")




@compat_router.get("/snapshot")
def compat_snapshot(
    time_s: float | None = Query(default=None, ge=0),
    step_s: int | None = Query(default=None, ge=1, le=3600),
    base_time: str | None = Query(default=None),
):
    payload = {"view": "snapshot"}
    if time_s is not None:
        payload["time_s"] = time_s
    if base_time:
        payload["base_time"] = base_time
    snapshot = sim_manager.query_view(payload) if time_s is not None else _snapshot_json()
    return _inter_snapshot_payload(snapshot, step_s=step_s)


@compat_router.get("/get_spacetime")
def compat_get_spacetime(
    time_s: float | None = Query(default=None, ge=0),
    step_s: int | None = Query(default=None, ge=1, le=3600),
):
    snapshot = sim_manager.query_view({"view": "snapshot", "time_s": time_s}) if time_s is not None else _snapshot_json()
    return {
        "simulation_time_s": _simulation_time_s(snapshot),
        "time_axis": _time_axis(snapshot, step_s=step_s),
        "orbit_source": sim_manager.orbit_catalog().get("orbit_source"),
        "analysis_scope": sim_manager.analysis_scope,
        "satellites": sim_manager.get_satellite_positions(),
        "links": snapshot.get("links", []),
    }


@compat_router.get("/get_links")
def compat_get_links():
    snapshot = _snapshot_json()
    return {"simulation_time_s": _simulation_time_s(snapshot), "links": snapshot.get("links", [])}


@compat_router.get("/get_interference")
def compat_get_interference():
    snapshot = _snapshot_json()
    return {
        "simulation_time_s": _simulation_time_s(snapshot),
        "interference": snapshot.get("jammers", []),
        "composite_interference": snapshot.get("kpi", {}).get("composite_interference", {"source_count": len(snapshot.get("jammers", []))}),
    }


@compat_router.get("/get_interference_model")
def compat_get_interference_model():
    snapshot = _snapshot_json()
    refs = sim_manager.itu_references()
    return {
        "simulation_time_s": _simulation_time_s(snapshot),
        "standards": refs.get("interference_standards", {}),
        "source_count": len(snapshot.get("jammers", [])),
        "interference": snapshot.get("jammers", []),
        "composite_interference": snapshot.get("kpi", {}).get("composite_interference", {"source_count": len(snapshot.get("jammers", []))}),
        "capabilities": sim_manager.capabilities(),
    }


@compat_router.get("/get_sinr")
def compat_get_sinr():
    snapshot = _snapshot_json()
    return {"simulation_time_s": _simulation_time_s(snapshot), "sinr": _sinr_records(snapshot)}


@compat_router.get("/get_propagation")
def compat_get_propagation(limit: int = Query(default=50, ge=1, le=500)):
    snapshot = _snapshot_json()
    records = []
    for link in snapshot.get("links", [])[:limit]:
        records.append({
            "link_id": link.get("link_id"),
            "src": link.get("source_id"),
            "dst": link.get("target_id"),
            "type": link.get("link_type"),
            "performance_metrics": link.get("performance_metrics", {}),
            "link_dynamics": {
                "range_km": link.get("range_km"),
                "doppler_shift_hz": link.get("doppler_hz"),
                "propagation_delay_ms": link.get("propagation_delay_ms"),
                "elevation_deg": link.get("elevation_deg"),
            },
            "itu_link_budget": link.get("link_budget", {}),
            "propagation_layers": link.get("propagation_loss", {}),
            "multi_source_interference": {"active_jammers": link.get("active_jammers", [])},
            "physical_consistency": link.get("physical_consistency", {}),
        })
    failed = [item for item in records if item.get("physical_consistency", {}).get("passed") is False]
    return {
        "simulation_time_s": _simulation_time_s(snapshot),
        "time_axis": _time_axis(snapshot),
        "standards": sim_manager.itu_references().get("propagation_standards", {}),
        "implementation_note": sim_manager.itu_references().get("implementation_note"),
        "summary": {
            "sampled_links": len(records),
            "consistency_passed": len(records) - len(failed),
            "consistency_failed": len(failed),
            "metrics": ["SNR", "SINR", "INR", "BER", "capacity_mbps", "availability", "propagation_delay_ms", "doppler_shift_hz"],
        },
        "propagation": records,
    }


@compat_router.get("/get_risk")
def compat_get_risk():
    snapshot = _snapshot_json()
    if not sim_manager.risk:
        raise HTTPException(400, "No scenario loaded")
    return {"simulation_time_s": _simulation_time_s(snapshot), "risk": sim_manager.risk.assess_dimensions(sim_manager.get_snapshot())}


@compat_router.get("/get_heatmap")
def compat_get_heatmap(
    time_s: float | None = Query(default=None, ge=0),
    step_s: int | None = Query(default=None, ge=1, le=3600),
):
    snapshot = sim_manager.query_view({"view": "snapshot", "time_s": time_s}) if time_s is not None else _snapshot_json()
    return {
        "simulation_time_s": _simulation_time_s(snapshot),
        "time_axis": _time_axis(snapshot, step_s=step_s),
        "situation_heatmap": snapshot.get("situation_heatmap", {}),
    }


@compat_router.get("/get_spectrum")
def compat_get_spectrum():
    snapshot = _snapshot_json()
    return {
        "simulation_time_s": _simulation_time_s(snapshot),
        "spectrum": snapshot.get("spectrum_grid"),
        "spectrum_resources": snapshot.get("spectrum_resources", {}),
    }


@compat_router.get("/get_spectrum_resources")
def compat_get_spectrum_resources(
    time_s: float | None = Query(default=None, ge=0),
    step_s: int | None = Query(default=None, ge=1, le=3600),
    link_type: str | None = Query(default=None),
    freq_min_ghz: float | None = Query(default=None),
    freq_max_ghz: float | None = Query(default=None),
    node: str | None = Query(default=None),
    region: str | None = Query(default=None),
    risk_min: float | None = Query(default=None, ge=0, le=100),
):
    if time_s is not None:
        snapshot = sim_manager.query_view({"view": "snapshot", "time_s": time_s})
        model = snapshot.get("spectrum_resources", {})
    else:
        model = sim_manager.spectrum_resources(
            link_type=link_type,
            freq_min_hz=freq_min_ghz * 1e9 if freq_min_ghz is not None else None,
            freq_max_hz=freq_max_ghz * 1e9 if freq_max_ghz is not None else None,
            node=node,
            region=region,
            risk_min=risk_min,
        )
        snapshot = _snapshot_json()
    return {"simulation_time_s": _simulation_time_s(snapshot), "time_axis": _time_axis(snapshot, step_s=step_s), "spectrum_resources": model}


@compat_router.get("/get_prediction")
def compat_get_prediction(horizons_s: str | None = Query(default=None)):
    horizons = [int(item.strip()) for item in horizons_s.split(",") if item.strip()] if horizons_s else [30, 60, 300, 600]
    snapshot = _snapshot_json()
    return {"simulation_time_s": _simulation_time_s(snapshot), "prediction": sim_manager.forecast(ForecastRequest(horizons_s=horizons))}


@compat_router.get("/prediction_compare")
def compat_prediction_compare():
    return sim_manager.prediction_compare()


@compat_router.get("/sparse/completion")
def compat_sparse_completion(
    time_s: float | None = Query(default=None, ge=0),
    step_s: int | None = Query(default=None, ge=1, le=3600),
    method: str = Query(default="auto"),
):
    if method and method != "auto":
        completed = sim_manager.complete_situational(CompletionRequest(method=method)).model_dump(mode="json")
        snapshot = completed
    else:
        snapshot = sim_manager.query_view({"view": "snapshot", "time_s": time_s}) if time_s is not None else _snapshot_json(sparse=True)
    return {
        "simulation_time_s": _simulation_time_s(snapshot),
        "time_axis": _time_axis(snapshot, step_s=step_s),
        "spectrum_completion": snapshot.get("spectrum_grid"),
        "situation_heatmap": snapshot.get("situation_heatmap", {}),
    }


@compat_router.post("/sparse/complete")
def compat_sparse_complete(payload: dict = Body(default={})):
    result = sim_manager.complete_situational(CompletionRequest(
        observation_rate=float(payload.get("observation_rate") or 0.25),
        method=str(payload.get("method") or "auto"),
    )).model_dump(mode="json")
    result["request"] = payload
    return result

@compat_router.post("/generate_constellation")
def compat_generate_constellation(payload: dict = Body(default={})):
    try:
        result = sim_manager.generate_constellation(payload)
        result["snapshot"] = _inter_snapshot_payload(_snapshot_json())
        return result
    except Exception as exc:
        raise HTTPException(400, str(exc))


@compat_router.post("/tle/load")
def compat_load_tle(payload: dict = Body(default={})):
    try:
        result = sim_manager.load_tle_catalog(payload)
        result["snapshot"] = _inter_snapshot_payload(_snapshot_json())
        return result
    except Exception as exc:
        raise HTTPException(400, str(exc))


@compat_router.get("/tle/catalog")
def compat_tle_catalog():
    return sim_manager.tle_catalog()


@compat_router.post("/orbit/load")
def compat_load_orbit_elements(payload: dict = Body(default={})):
    try:
        result = sim_manager.load_orbital_elements(payload)
        result["snapshot"] = _inter_snapshot_payload(_snapshot_json())
        return result
    except Exception as exc:
        raise HTTPException(400, str(exc))


@compat_router.get("/orbit/catalog")
def compat_orbit_catalog():
    return sim_manager.orbit_catalog()


@compat_router.post("/analysis/scope")
def compat_analysis_scope(payload: dict = Body(default={})):
    try:
        return sim_manager.configure_analysis_scope(AnalysisScopeRequest(**payload))
    except Exception as exc:
        raise HTTPException(400, str(exc))


@compat_router.get("/get_itu_references")
def compat_get_itu_references():
    return sim_manager.itu_references()


@compat_router.get("/capabilities")
def compat_capabilities():
    return sim_manager.capabilities()


@compat_router.get("/history")
def compat_history():
    return sim_manager.history_events()


@compat_router.post("/prediction/forecast")
def compat_prediction_forecast(payload: dict = Body(default={})):
    horizons = payload.get("horizons_s") or [30, 60, 300, 600]
    if isinstance(horizons, str):
        horizons = [int(item.strip()) for item in horizons.split(",") if item.strip()]
    return sim_manager.forecast(ForecastRequest(horizons_s=horizons, link_ids=payload.get("link_ids")))


@compat_router.post("/feedback/submit")
def compat_feedback_submit(payload: dict = Body(default={})):
    return sim_manager.submit_feedback(payload)


@compat_router.get("/feedback/list")
def compat_feedback_list(limit: int = Query(default=50, ge=1, le=500)):
    return sim_manager.feedback_samples(limit)


@compat_router.post("/query")
def compat_query(payload: dict = Body(default={})):
    try:
        return sim_manager.query_view(payload)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except RuntimeError as exc:
        raise HTTPException(400, str(exc))


@compat_router.get("/export/batch")
def compat_export_batch(
    start_s: int = Query(default=0, ge=0),
    end_s: int = Query(default=3600, ge=0),
    step_s: int = Query(default=300, ge=1),
):
    return sim_manager.batch_export(start_sec=start_s, end_sec=end_s, step_sec=step_s)


@compat_router.get("/export/report")
def compat_export_report():
    return sim_manager.report_export()


@compat_router.post("/llm/scenario/draft")
def compat_llm_scenario_draft(payload: dict = Body(default={})):
    return sim_manager.llm_scenario_draft(str(payload.get("prompt") or ""), allow_online_llm=bool(payload.get("allow_online_llm", True)))


@compat_router.post("/llm/scenario/validate")
def compat_llm_scenario_validate(payload: dict = Body(default={})): 
    return sim_manager.llm_scenario_validate(payload.get("draft") or payload)


@compat_router.post("/llm/scenario/confirm")
def compat_llm_scenario_confirm(payload: dict = Body(default={})):
    return sim_manager.confirm_llm_scenario_draft(payload.get("draft") or {}, confirmed=bool(payload.get("confirmed")), provenance=payload.get("provenance") or {})


@compat_router.get("/scenarios/library")
def compat_scenario_library():
    return {"items": sim_manager.list_scenario_library()}


@compat_router.post("/scenarios/library/load")
def compat_load_scenario_from_library(payload: dict = Body(default={})):
    return sim_manager.load_scenario_from_library(str(payload.get("library_key") or ""))


@compat_router.post("/llm/causal/report")
def compat_llm_causal_report(payload: dict = Body(default={})):
    return sim_manager.llm_causal_report(payload)


@compat_router.post("/llm/report")
def compat_llm_report(payload: dict = Body(default={})):
    return sim_manager.llm_report(payload)

@compat_router.get("/agent/status")
def compat_agent_status():
    return agent_status()


@compat_router.post("/agent/chat")
def compat_agent_chat(payload: dict = Body(default={})):
    return sim_manager.agent_chat(AgentChatRequest(
        question=str(payload.get("question") or ""),
        include_context=bool(payload.get("include_context", True)),
        history=payload.get("history") or [],
    ))


@compat_router.post("/cognitive/explain")
def compat_cognitive_explain(payload: dict = Body(default={})):
    return sim_manager.cognitive_explain(payload)


@compat_router.post("/cognitive/what-if")
def compat_cognitive_what_if(payload: dict = Body(default={})):
    return sim_manager.cognitive_what_if(payload)


@compat_router.post("/cognitive/recommend")
def compat_cognitive_recommend(payload: dict = Body(default={})):
    return sim_manager.cognitive_recommend(payload)
