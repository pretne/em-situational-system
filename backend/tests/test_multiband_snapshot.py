"""Independent power balances, EM propagation, and replay for civil downlinks."""

import json
import math

import pytest

from app.models.multiband import (
    MultiBandScenario, MultiBandSnapshot, ReceiverSpec, ReceptionTask,
)
from app.models.coexistence import CivilTransmitter
from app.models.schemas import GroundStationModel
from app.services.coexistence import EPOCH, reference_scenario, run_study
from app.services.multiband import MultiBandEngine
from app.services.multiband_study import (
    MultiBandStudy, civil_emission, from_legacy, run_multiband_study,
)
from scripts.run_multiband_study import bundle, demo_study, read_study

LINK = "system_a_rx_a"


def _replace(model, **changes):
    return type(model).model_validate({**dict(model), **changes})


def _only(study, *indices):
    scenario = _replace(study.scenario, emissions=tuple(study.scenario.emissions[i] for i in indices))
    return _replace(study, scenario=scenario)


def _bench():
    carrier = CivilTransmitter(channel={"band": "lower", "center_mhz": 12000, "bandwidth_mhz": 50},
                               power_dbm=0, shoulder_width_mhz=0, shoulder_attenuation_db=30)
    sources = tuple(civil_emission(f"system_{key}", carrier) for key in "abc")
    return _replace(demo_study().scenario, emissions=sources)


def test_milliwatt_aggregation_with_two_carriers_on_same_satellite():
    scenario = _bench()
    a, b, c = scenario.emissions
    c = _replace(c, satellite_id=a.satellite_id, system_id=a.system_id)
    engine = MultiBandEngine(_replace(scenario, emissions=(a, b, c)))
    sample = engine.evaluate_link(LINK, EPOCH, engine.emitted)
    assert sample.status == "valid"
    assert sample.signal_mw == pytest.approx(1)
    assert sample.interference_mw == pytest.approx(2)
    assert sample.interference_dbm == pytest.approx(3.01029995664)
    assert sample.by_emission_mw == pytest.approx({"system_b": 1, "system_c": 1})
    assert sample.band_matrix_mw["lower"]["lower"] == pytest.approx(2)
    assert [c.channel_relation for c in sample.contributions] == ["co_center", "co_center"]
    assert MultiBandSnapshot.model_validate_json(sample.model_dump_json()) == sample


def test_missing_geometry_invisibility_and_zero_interference_are_distinct():
    engine = MultiBandEngine(_bench())
    spectra = dict(engine.emitted)
    del spectra["system_b"]
    missing = engine.evaluate_link(LINK, EPOCH, spectra)
    assert missing.status == "missing_data"
    assert missing.missing_emission_ids == ("system_b",)
    assert missing.interference_mw is None and missing.sinr_db is None
    assert missing.band_matrix_mw is None
    spectra.update(system_b=(), system_c=())
    clean = engine.evaluate_link(LINK, EPOCH, spectra)
    assert clean.status == "valid"
    assert clean.interference_mw == 0 and clean.interference_dbm is None
    assert clean.sinr_db == pytest.approx(10 * math.log10(1 / clean.noise_mw))
    spectra["system_a"] = ()
    hidden = engine.evaluate_link(LINK, EPOCH, spectra)
    assert hidden.status == "target_not_visible"
    assert hidden.signal_mw is None and hidden.interference_mw is None and hidden.sinr_db is None


def test_desired_shoulders_not_counted_as_signal_or_interference():
    scenario = _bench()
    desired = _replace(scenario.emissions[0], shoulder_width_hz=50e6, shoulder_attenuation_db=10)
    receiver = _replace(scenario.receivers[0], center_hz=12050e6)
    engine = MultiBandEngine(_replace(scenario, emissions=(desired,), receivers=(receiver,)))
    sample = engine.evaluate_link(LINK, EPOCH, engine.emitted)
    assert sample.status == "no_desired_power"
    assert sample.signal_mw == 0 and sample.interference_mw == 0 and sample.sinr_db is None
    assert sample.desired_shoulder_mw == pytest.approx(1 / 12)


def test_registry_and_wrong_spectrum_are_rejected():
    scenario = _bench()
    a, b, c = scenario.emissions
    with pytest.raises(ValueError, match="duplicate emission"):
        _replace(scenario, emissions=(a, b, b))
    with pytest.raises(ValueError, match="inconsistent channel"):
        _replace(scenario, emissions=(a, b, _replace(c, channel=_replace(a.channel, center_hz=12010e6))))
    with pytest.raises(ValueError, match="unknown receiver or emission"):
        _replace(scenario, emissions=(b, c))
    with pytest.raises(ValueError, match="duplicate link"):
        _replace(scenario, tasks=scenario.tasks * 2)
    engine = MultiBandEngine(scenario)
    with pytest.raises(ValueError, match="registry"):
        engine.evaluate_link(LINK, EPOCH, {"system_a": engine.emitted["system_b"]})


def test_two_ground_stations_share_carriers_but_not_received_power():
    study = demo_study()
    first = run_multiband_study(study)[0]
    other_station = GroundStationModel(id="second", name="second", latitude=1, longitude=4)
    rx = ReceiverSpec(receiver_id="second_rx", station_id="second", center_hz=12e9, bandwidth_hz=50e6)
    extra = ReceptionTask(link_id="extra", receiver_id=rx.receiver_id, desired_emission_id="system_a")
    scenario = _replace(study.scenario, receivers=study.scenario.receivers + (rx,),
                        tasks=study.scenario.tasks + (extra,))
    extended = _replace(study, steps=1, stations=study.stations + (other_station,), scenario=scenario)
    samples = {s.link_id: s for s in run_multiband_study(extended)}
    assert samples[LINK] == first
    second = samples["extra"]
    assert second.status == "valid" and len(second.contributions) == 2
    assert second.geometry_by_satellite["system_b"] != first.geometry_by_satellite["system_b"]
    assert second.by_emission_mw["system_b"] != first.by_emission_mw["system_b"]
    with pytest.raises(ValueError, match="unknown ground station"):
        _replace(extended, stations=study.stations)


@pytest.mark.parametrize("case", ["reference", "co_channel", "adjacent", "out_of_band"])
def test_full_dynamic_recalculation_against_legacy(case):
    original = reference_scenario(case)
    old = run_study(original)["samples"]
    new = run_multiband_study(from_legacy(original))
    assert len(new) == 15
    for ref, actual in zip(old, new, strict=True):
        assert actual.timestamp.isoformat() == ref["timestamp"]
        assert actual.link_id == ref["link_id"]
        assert ("system_a" in actual.visible_emission_ids) == ref["signal_visible"]
        assert ("system_b" in actual.visible_emission_ids) == ref["other_visible"]
        assert 10 * math.log10(actual.noise_mw) == pytest.approx(ref["noise_dbm"], abs=1e-6)
        assert actual.status == ("valid" if ref["signal_visible"] else "target_not_visible")
        for field in ("sinr_db", "interference_dbm"):
            if ref[field] is None:
                assert getattr(actual, field) is None
            else:
                assert getattr(actual, field) == pytest.approx(ref[field], abs=1e-6)
        for old_row, row in zip(ref["contributions"], actual.contributions, strict=True):
            assert row.power_mw == pytest.approx(old_row["power_mw"], rel=1e-9, abs=0)
            assert row.low_hz == old_row["low_mhz"] * 1e6
            assert row.high_hz == old_row["high_mhz"] * 1e6


def test_dynamic_superposition_and_matrix_balance():
    study = demo_study()
    clean, b, c, both = [run_multiband_study(_only(study, *subset))
                         for subset in [(0,), (0, 1), (0, 2), (0, 1, 2)]]
    assert sum(s.status == "valid" for s in both) == 13
    assert both[0].sinr_db == pytest.approx(12.14073164, abs=1e-6)
    for ref, xb, xc, all_sources in zip(clean, b, c, both, strict=True):
        assert ref.timestamp == xb.timestamp == xc.timestamp == all_sources.timestamp
        if ref.status != "valid":
            assert all_sources.status == ref.status
            continue
        assert ref.interference_mw == 0
        assert ref.signal_mw == all_sources.signal_mw
        expected = xb.interference_mw + xc.interference_mw
        assert all_sources.interference_mw == pytest.approx(expected, rel=1e-12, abs=0)
        matrix = all_sources.band_matrix_mw
        assert matrix["upper"]["lower"] == xb.interference_mw
        assert matrix["lower"]["lower"] == xc.interference_mw
        assert math.fsum(r.power_mw for r in all_sources.contributions) == pytest.approx(expected, rel=1e-12, abs=0)
        assert ref.sinr_db - all_sources.sinr_db == pytest.approx(
            10 * math.log10(1 + expected / ref.noise_mw), abs=1e-10)


def test_replay_uses_configuration_only(tmp_path):
    demo = demo_study()
    assert MultiBandStudy.model_validate_json(demo.model_dump_json()) == demo
    data = bundle(demo)
    path = tmp_path / "bundle.json"
    path.write_text(json.dumps({**data, "samples": []}), encoding="utf-8")
    assert bundle(read_study(path)) == data
