"""Test suite for EMS platform."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.models.schemas import CompletionRequest, DataMode, ExperimentConfig
from app.services.data_source import DataSourceService
from app.services.experiments import ExperimentService
from app.services.scenario_manager import SimulationManager
from app.services.spectrum import classify_spectrum_relation, freq_overlap


@pytest.fixture
def manager():
    mgr = SimulationManager()
    path = Path(__file__).resolve().parents[2] / "data" / "scenarios" / "demo_leo_v0.json"
    mgr.load_scenario(path)
    return mgr


def test_scenario_loads(manager):
    assert manager.scenario is not None
    assert len(manager.satellites) == 50


def test_simulation_step(manager):
    snap = manager.step()
    assert snap.timestamp is not None
    assert len(snap.links) > 0


def test_sparse_completion(manager):
    snap = manager.complete_situational(CompletionRequest(observation_rate=0.25))
    assert snap.spectrum_grid.completed


def test_freq_overlap():
    assert freq_overlap(14e9, 100e6, 14e9, 100e6) == 100e6
    assert classify_spectrum_relation(14e9, 100e6, 14e9, 100e6) == "co_channel"


def test_prediction(manager):
    for _ in range(5):
        manager.step()
    from app.models.schemas import PredictionRequest

    pred = manager.predict(PredictionRequest(horizon_sec=60))
    assert pred["horizon_sec"] == 60
    assert "link_predictions" in pred


def test_switch_data_mode(manager, monkeypatch):
    tle_text = "ISS\n1 25544U 98067A   24169.50000000  .00016717  00000+0  10270-3 0  9990\n2 25544  51.6410 281.2065 0004932 146.5159 300.8432 15.50000000000019\n"

    class OkResponse:
        text = tle_text

        @staticmethod
        def raise_for_status():
            return None

    monkeypatch.setattr("app.services.data_source.httpx.get", lambda *args, **kwargs: OkResponse())
    mode = manager.set_mode(DataMode.ONLINE)
    assert mode.mode == DataMode.ONLINE
    assert mode.scenario_path == "tle_online_v0.json"
    assert mode.data_sources
    assert mode.data_sources[0].source_type == "online_tle"

    mode = manager.set_mode(DataMode.SIMULATION)
    assert mode.mode == DataMode.SIMULATION
    assert mode.scenario_path == "demo_leo_v0.json"
    assert manager.scenario is not None
    assert manager.scenario.constellation["type"] == "walker"


def test_experiment_run_and_manual_cleanup(tmp_path):
    service = ExperimentService(storage_dir=tmp_path, enable_persistence=False)
    run = service.create_experiment(ExperimentConfig(
        name="pytest_validation",
        scenario_paths=["demo_leo_v0.json"],
        observation_rates=[0.25],
        prediction_horizons_sec=[60],
        completion_methods=["kriging", "idw"],
        simulation_steps=4,
        step_delta_sec=5,
        export_formats=["json", "csv"],
    ))
    finished = service.run_experiment(run.experiment_id)

    assert finished.total_cases == 1
    assert finished.completed_cases == 1
    assert finished.cases
    assert finished.summary.total_cases == 1
    assert finished.summary.best_completion_method in {"kriging", "idw"}
    assert all(Path(item.file_path).exists() for item in finished.exports)

    replay = service.replay_case(finished.experiment_id, finished.cases[0].case_id)
    assert replay["time_series"]
    assert replay["comparison"]

    progress = service.get_progress(finished.experiment_id)
    assert progress["completed_cases"] == 1
    assert progress["total_cases"] == 1

    result_dir = Path(finished.result_dir)
    assert result_dir.exists()
    deleted = service.delete_experiment(finished.experiment_id)
    assert deleted["deleted"] is True
    assert not result_dir.exists()
    assert service.list_experiments() == []


def test_clear_experiments(tmp_path):
    service = ExperimentService(storage_dir=tmp_path, enable_persistence=False)
    for index in range(2):
        service.create_experiment(ExperimentConfig(name=f"exp_{index}", scenario_paths=["demo_leo_v0.json"]))
    assert len(service.list_experiments()) == 2
    cleared = service.clear_experiments()
    assert cleared["deleted"] is True
    assert service.list_experiments() == []


def test_heal_stale_running_experiment(tmp_path):
    source = Path(__file__).resolve().parents[2] / "data" / "experiments" / "exp_20260623_091821_7c44ef" / "run.json"
    target_dir = tmp_path / "exp_20260623_091821_7c44ef"
    target_dir.mkdir(parents=True, exist_ok=True)
    target_run = target_dir / "run.json"
    target_run.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")

    service = ExperimentService(storage_dir=tmp_path, enable_persistence=False)
    run = service.get_experiment("exp_20260623_091821_7c44ef")

    assert run.status.value == "completed"
    assert run.finished_at is not None
    assert run.summary.total_cases == 8
    assert len(run.exports) == 2
    assert {item.format for item in run.exports} == {"json", "csv"}


def test_online_tle_cache_fallback(tmp_path, monkeypatch):
    service = DataSourceService(cache_dir=tmp_path)
    tle_text = "ISS\n1 25544U 98067A   24169.50000000  .00016717  00000+0  10270-3 0  9990\n2 25544  51.6410 281.2065 0004932 146.5159 300.8432 15.50000000000019\n"

    class OkResponse:
        text = tle_text

        @staticmethod
        def raise_for_status():
            return None

    monkeypatch.setattr("app.services.data_source.httpx.get", lambda *args, **kwargs: OkResponse())
    first_text, first_info = service.resolve_tle("https://example.com/tle.txt", tmp_path)
    assert first_text == tle_text
    assert first_info.cache_status == "fresh"

    def fail_fetch(*args, **kwargs):
        raise RuntimeError("network unavailable")

    monkeypatch.setattr("app.services.data_source.httpx.get", fail_fetch)
    cached_text, cached_info = service.resolve_tle("https://example.com/tle.txt", tmp_path)
    assert cached_text == tle_text
    assert cached_info.cache_status == "stale_fallback"



