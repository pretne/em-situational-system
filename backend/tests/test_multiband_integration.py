"""Exercise the actual EM routes with isolated in-process simulation state."""

import json
import math
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import db
from app.services.coexistence import reference_scenario
from app.services.multiband_study import from_legacy
from app.services.propagation import ber_from_sinr, capacity_mbps, sinr_to_risk
from app.services.scenario_manager import SimulationManager

V2 = "/api/v2/research/coexistence"
SCENARIOS = Path(__file__).resolve().parents[2] / "data" / "scenarios"
DEMO = SCENARIOS / "civil_multiband_v1.json"
LINK = "system_a_rx_a"


@pytest.fixture
def manager(monkeypatch):
    # Loading the existing HTTP routes also imports the experiment history service.
    # Keep those import-time writes away from the developer's database.
    engine = create_engine("sqlite:///:memory:")
    db.Base.metadata.create_all(engine)
    monkeypatch.setattr(db, "engine", engine)
    monkeypatch.setattr(db, "SessionLocal", sessionmaker(bind=engine))
    from app.api import routes

    manager = SimulationManager()
    monkeypatch.setattr(routes, "sim_manager", manager)
    yield manager
    engine.dispose()


@pytest.fixture
def client(manager):
    from app.main import app

    return TestClient(app)


def test_http_library_step_and_study_agree_at_every_sample(manager, client):
    key = f"builtin:{DEMO.name}"
    records = client.get("/api/v1/scenarios/library").json()["items"]
    record = next(r for r in records if r["library_key"] == key)
    assert record["satellite_count"] == record["civil_carrier_count"] == 3
    assert record["civil_band_count"] == 2
    loaded = client.post("/api/v1/scenarios/library/load", json={"library_key": key})
    assert loaded.status_code == 200, loaded.text
    study = client.get(V2 + "/reference").json()
    current = client.get("/api/v1/scenario/current").json()
    copied = client.get("/api/v1/scenario/multiband-study")
    assert copied.status_code == 200
    assert client.post(V2 + "/simulate", json=copied.json()).json()["samples"] == client.post(
        V2 + "/simulate", json=study).json()["samples"]
    assert current["civil_coexistence"] == study["scenario"]
    result = client.post(V2 + "/simulate", json=study)
    assert result.status_code == 200, result.text
    assert result.json()["study"] == study
    samples = result.json()["samples"]
    assert len(samples) == 15
    first = samples[0]
    assert len(first["received_spectrum"]) == 7
    for row in first["contributions"]:
        parent, = [part for part in first["received_spectrum"]
                   if part["emission_id"] == row["emission_id"] and part["segment_id"] == row["tx_segment_id"]]
        assert parent["psd_mw_hz"] == row["psd_mw_hz"]
        assert parent["low_hz"] <= row["low_hz"] < row["high_hz"] <= parent["high_hz"]
    assert not samples[-1]["received_spectrum"]
    for index, expected in enumerate(samples):
        response = (client.post("/api/v1/simulation/step") if index
                    else client.get("/api/v1/situational/current"))
        assert response.status_code == 200, response.text
        snap = response.json()
        assert snap["timestamp"] == expected["timestamp"]
        assert snap["multiband"] == {LINK: expected}
        assert "sgl_system_a_rx_a" not in {x["link_id"] for x in snap["links"]}
        link, = [x for x in snap["links"] if x["link_id"] == LINK]
        assert link["link_budget"]["status"] == expected["status"]
        assert link["center_freq_hz"] == 12e9
        if expected["status"] != "valid":
            assert not link["visible"] and expected["sinr_db"] is None
            continue
        assert link["visible"]
        assert link["rx_power_dbm"] == pytest.approx(10 * math.log10(expected["signal_mw"]))
        assert link["noise_power_dbm"] == pytest.approx(10 * math.log10(expected["noise_mw"]))
        assert link["sinr_db"] == expected["sinr_db"]
        assert link["risk_level"] == sinr_to_risk(expected["sinr_db"]).value
        assert link["ber"] == ber_from_sinr(expected["sinr_db"], "QPSK")
        assert link["capacity_mbps"] == capacity_mbps(50e6, expected["sinr_db"])
        assert link["link_budget"]["interference_mw"] == expected["interference_mw"]
        assert link["interference_power_dbm"] == (expected["interference_dbm"]
                                                  if expected["interference_mw"] else -999)
        assert link["physical_consistency"]["passed"]


@pytest.mark.parametrize("case", ["reference", "co_channel", "adjacent", "out_of_band"])
def test_legacy_scenario_migration_and_default_link_isolation(manager, tmp_path, case, client):
    original = reference_scenario(case)
    study = from_legacy(original)
    data = json.loads(DEMO.read_text(encoding="utf-8"))
    data["civil_coexistence"] = study.scenario.model_dump(mode="json")
    path = tmp_path / "config.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    manager.load_scenario(path)
    v1 = client.post("/api/v1/research/coexistence/simulate", json=original.model_dump(mode="json"))
    assert v1.status_code == 200
    v2 = client.post(V2 + "/simulate", json=study.model_dump(mode="json"))
    assert v2.status_code == 200
    for index, (old, new) in enumerate(zip(v1.json()["samples"], v2.json()["samples"], strict=True)):
        snap = manager.step() if index else manager.get_snapshot()
        actual = snap.multiband[LINK]
        assert actual.model_dump(mode="json") == new
        if old["sinr_db"] is not None:
            assert actual.sinr_db == pytest.approx(old["sinr_db"], abs=1e-6)
        else:
            assert actual.sinr_db is None
    data.pop("civil_coexistence")
    path.write_text(json.dumps(data), encoding="utf-8")
    manager.load_scenario(path)
    baseline = manager.get_snapshot()
    assert "multiband" not in baseline.model_dump()
    assert "civil_coexistence" not in manager.scenario.model_dump()
    assert "sgl_system_a_rx_a" in {link.link_id for link in baseline.links}
    manager.load_scenario(DEMO)
    enabled = manager.get_snapshot()
    assert [x for x in enabled.links if x.link_id != LINK] == [
        x for x in baseline.links if x.link_id != "sgl_system_a_rx_a"
    ]


def test_nonideal_filter_makes_it_through_both_json_boundaries(manager, tmp_path, client):
    study = client.get(V2 + "/reference").json()
    receiver = study["scenario"]["receivers"][0]
    receiver["response"] = [
        {"offset_low_hz": -25e6, "offset_high_hz": 25e6, "attenuation_db": 0},
        {"offset_low_hz": 25e6, "offset_high_hz": 125e6, "attenuation_db": 10},
    ]
    receiver["noise_figure_db"] = 5
    data = json.loads(DEMO.read_text(encoding="utf-8"))
    data["civil_coexistence"] = study["scenario"]
    path = tmp_path / "filtered.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    manager.load_scenario(path)
    snap = manager.get_snapshot()
    link = next(x for x in snap.links if x.link_id == LINK)
    result = client.post(V2 + "/simulate", json=study)
    assert result.status_code == 200, result.text
    assert result.json()["samples"][0] == snap.multiband[LINK].model_dump(mode="json")
    assert link.link_budget["equivalent_bandwidth_hz"] == 60e6
    assert link.noise_power_dbm == pytest.approx(-174 + 10 * math.log10(60e6) + 5)
    assert any(r.region == "skirt" for r in snap.multiband[LINK].contributions)


def test_bad_reference_and_scope_do_not_leave_stale_snapshots(manager, tmp_path):
    manager.load_scenario(DEMO)
    original = manager.get_snapshot()
    bad = manager.scenario.model_dump(mode="json")
    bad["civil_coexistence"]["emissions"][0]["satellite_id"] = "absent"
    path = tmp_path / "broken.json"
    path.write_text(json.dumps(bad), encoding="utf-8")
    with pytest.raises(ValueError, match="unknown satellite"):
        manager.load_scenario(path)
    assert manager.get_snapshot() == original
    manager.analysis_scope = {"region": "isl"}
    assert manager.get_snapshot().multiband == {}
    manager.analysis_scope = {"region": "sgl"}
    assert manager.get_snapshot().multiband == original.multiband


def test_isolated_v2_rejects_invalid_input_without_switching_main_scenario(manager, client):
    assert client.get("/api/v1/scenario/multiband-study").status_code == 409
    study = client.get(V2 + "/reference").json()
    study["steps"] = 10**9
    assert client.post(V2 + "/simulate", json=study).status_code == 422
    study["steps"] = 1
    study["scenario"]["receivers"][0]["response"] = []
    assert client.post(V2 + "/simulate", json=study).status_code == 422
    assert manager.scenario is None


def test_multiband_export_follows_current_time_and_scope(manager):
    manager.load_scenario(DEMO)
    expected = manager.get_snapshot().model_dump(mode="json")["multiband"]
    assert manager.report_export()["multiband"] == expected
    rows = manager.batch_export(0, 20, 20)["items"]
    assert rows[0]["multiband"] == expected
    assert rows[1]["multiband"] == manager.step().model_dump(mode="json")["multiband"]
