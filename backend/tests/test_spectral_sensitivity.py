"""Sensitivity sweep controls, analytic intersection limits and archived references."""

import csv
import hashlib
import json
import math
from pathlib import Path
from statistics import median

import pytest

from app.services.emission_spectrum import build_emission
from app.services.multiband_study import bundle
from scripts.run_multiband_study import read_study
from scripts.run_spectral_sensitivity import LEVELS, cases, common_keys, compare, run

DATA = Path(__file__).resolve().parents[2] / "data" / "thesis-coexistence"


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def archive(tmp_path_factory):
    out = tmp_path_factory.mktemp("sensitivity") / "study"
    run(out)
    return out


@pytest.mark.parametrize("name,original", [
    ("abc", "multiband-acceptance/em-multiband-visualization.json"),
    ("tx30_rx30", "spectral-factorial-v1/T1R1.json"),
])
def test_reference_samples(archive, name, original):
    assert read(archive / f"{name}.json")["samples"] == read(DATA / original)["samples"]


def test_abc_analytic_edges(archive):
    for case, b_width, c_width in (("abc", 30, 5), ("abc_b170", 0, 5),
                                   ("abc_b175", 5, 5), ("abc_c70", 30, 0)):
        sample = read(archive / f"{case}.json")["samples"][0]
        for key, width in (("system_b", b_width), ("system_c", c_width)):
            shoulder = next(s for s in sample["received_spectrum"]
                            if s["emission_id"] == key and s["component"] == "shoulder")
            expected = width * 1e6 * shoulder["psd_mw_hz"]
            assert sample["by_emission_mw"][key] == pytest.approx(expected, rel=1e-12, abs=0)


def test_wide_channels(archive):
    for gap, widths in ((10, [10, 10, 10]), (20, [20]), (40, [])):
        data = read(archive / f"wide_gap{gap}.json")
        sample = data["samples"][0]
        assert sample["equivalent_bandwidth_hz"] == 240.04e6
        parts = sample["contributions"]
        assert [(c["high_hz"] - c["low_hz"]) / 1e6 for c in parts] == widths
        if gap == 20:
            assert (parts[0]["component"], parts[0]["region"]) == ("shoulder", "skirt")
        if gap == 40:
            assert sample["interference_mw"] == 0 and sample["interference_dbm"] is None


def test_matched_statistics(archive):
    manifest = read(archive / "manifest.json")
    common = set(manifest["paired_timestamps"])
    assert len(common) == 11
    with (archive / "samples.csv").open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 300
    assert all(0 <= float(r["b_share_pct"]) <= 100 for r in rows if r["b_share_pct"])
    assert all(r["drop_db"] == "" for r in rows if r["status"] == "target_not_visible")
    with (archive / "summary.csv").open(encoding="utf-8", newline="") as f:
        summary = {r["case"]: r for r in csv.DictReader(f)}
    for key, record in summary.items():
        paired = [r for r in rows if r["case"] == key and r["timestamp"] in common]
        assert len(paired) == 11 and all(r["all_visible"] == "True" for r in paired)
        assert float(record["median_drop_db"]) == median(float(r["drop_db"]) for r in paired)
    for level in LEVELS:
        for pattern in (f"tx{level}_rx{{}}", f"tx{{}}_rx{level}"):
            low, mid, high = [float(summary[pattern.format(n)]["median_drop_db"]) for n in LEVELS]
            assert low > mid > high > 0
    assert [summary[k]["all_visible"] for k in ("lon-2", "tx30_rx30", "lon+2")] == ["11", "12", "13"]


def test_power_and_repeatability(archive):
    manifest = read(archive / "manifest.json")
    assert len(set(manifest["baseline_by_case"].values())) == 7
    for filename, sha in manifest["file_sha256"].items():
        path = archive / filename
        assert hashlib.sha256(path.read_bytes()).hexdigest() == sha
        if path.suffix == ".json":
            study = read_study(path)
            assert bundle(study) == read(path)
            for source in study.scenario.emissions:
                mw = math.fsum((s.high_hz - s.low_hz) * s.psd_mw_hz for s in build_emission(source))
                assert mw == pytest.approx(1000, rel=1e-12)
    with pytest.raises(FileExistsError):
        run(archive)


def test_reject_mismatch(archive):
    name = "tx30_rx30"
    baseline = read(archive / "manifest.json")["baseline_by_case"][name]
    off = read(archive / f"{baseline}.json")
    off["samples"][0]["noise_mw"] *= 2
    with pytest.raises(ValueError, match="mismatched baseline"):
        list(compare(name, bundle(cases()[name]), off))
    with pytest.raises(ValueError, match="no shared"):
        common_keys({"x": [{"all_visible": False}]})
