"""Cross-check the synthetic E3 × E4 pass without reusing the segment integrator."""

import csv
import hashlib
import json
import math

import pytest

from app.services.emission_spectrum import build_emission
from app.services.multiband_study import bundle
from scripts.run_multiband_study import read_study
from scripts.run_spectral_factorial import BASELINES, CASES, paired_rows, run, studies, summarize


@pytest.fixture
def runs():
    return {case: bundle(study) for case, study in studies().items()}


def test_frozen_controls_and_power():
    arms = studies()
    base = arms["T0R0"]
    assert set(arms) == set(CASES + BASELINES)
    for case, study in arms.items():
        assert study.model_dump(exclude={"scenario"}) == base.model_dump(exclude={"scenario"})
        assert study.scenario.tasks == base.scenario.tasks
        assert study.scenario.receivers == arms["off" + case[-2:]].scenario.receivers
        a, *others = study.scenario.emissions
        assert a == base.scenario.emissions[0]
        assert a.channel.edges == (11975e6, 12025e6)
        if case in BASELINES:
            assert not others
            continue
        b, = others
        assert b.channel.edges == (12195e6, 12245e6)
        assert b == arms[case[:2] + "R0"].scenario.emissions[1]
        assert b.total_power_dbm == 30
        emitted = math.fsum(s.psd_mw_hz * (s.high_hz - s.low_hz) for s in build_emission(b))
        assert emitted == pytest.approx(1000, rel=1e-12)


def test_independent_overlap_widths_and_noise(runs):
    # B lower shoulder [11995,12195), Rx upper skirt [12025,12225) in MHz.
    # Use propagated, unfiltered density from each source segment, not its contributions.
    for row in paired_rows(runs):
        case = row["case"]
        sample = runs[case]["samples"][row["elapsed_s"] // 20]
        rx_gain = 0.001 if case.endswith("R1") else 0
        assert row["equivalent_bandwidth_hz"] == 50e6 + 400e6 * rx_gain
        assert row["noise_mw"] == pytest.approx(
            runs["offR0"]["samples"][0]["noise_mw"] * (1 + 8 * rx_gain), rel=1e-12, abs=0
        )
        if row["elapsed_s"] >= 260:
            assert row["status"] == "target_not_visible"
            assert row["drop_db"] is row["interference_mw"] is row["main_skirt_mw"] is None
            continue
        if case in BASELINES or case == "T0R0" or row["elapsed_s"] == 240:
            assert row["drop_db"] == row["interference_mw"] == 0
            assert row["interference_dbm"] is None
            continue
        density = {s["low_hz"]: s["psd_mw_hz"] for s in sample["received_spectrum"]
                   if s["emission_id"] == "system_b"}
        lower = density[11995e6] if case.startswith("T1") else 0
        expected = (lower * 30e6, density[12195e6] * 30e6 * rx_gain, lower * 170e6 * rx_gain)
        actual = (row["shoulder_passband_mw"], row["main_skirt_mw"], row["shoulder_skirt_mw"])
        assert actual == pytest.approx(expected, rel=1e-12, abs=0)
        assert row["interference_mw"] == pytest.approx(sum(expected), rel=1e-12, abs=0)
        assert row["drop_db"] > 0


def test_paired_vs_valid_statistics(runs):
    rows = paired_rows(runs)
    assert len(rows) == 90
    stats = summarize(rows)
    assert all((r["samples"], r["valid"], r["both_visible"]) == (15, 13, 12) for r in stats)
    assert stats[0]["paired_max_drop_db"] == 0
    for r in stats[1:]:
        assert 0 < r["valid_median_drop_db"] < r["paired_median_drop_db"] < r["paired_max_drop_db"]
    assert stats[3]["paired_max_drop_db"] == pytest.approx(0.048008739, abs=1e-8)


@pytest.mark.parametrize("field", ["timestamp", "status", "signal_mw", "noise_mw", "geometry_by_satellite"])
def test_reject_unpaired_sample(runs, field):
    runs["T1R1"]["samples"][0][field] = None
    with pytest.raises(ValueError, match="T1R1"):
        paired_rows(runs)


def test_archive_replays_without_overwrite(tmp_path):
    out = tmp_path / "pass"
    run(out)
    with pytest.raises(FileExistsError):
        run(out)
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    for filename, sha in manifest["file_sha256"].items():
        assert hashlib.sha256((out / filename).read_bytes()).hexdigest() == sha
    for case in CASES + BASELINES:
        path = out / f"{case}.json"
        assert bundle(read_study(path)) == json.loads(path.read_text(encoding="utf-8"))
    with (out / "samples.csv").open(encoding="utf-8", newline="") as f:
        records = list(csv.DictReader(f))
    assert len(records) == 90
    assert records[-1]["drop_db"] == ""
