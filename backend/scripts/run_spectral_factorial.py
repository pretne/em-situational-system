"""E3 × E4: two synthetic emission shapes, two receiver responses and matched baselines."""

import argparse
import csv
import hashlib
import json
import math
from pathlib import Path
from statistics import median

from app.models.multiband import EmissionSpec, ProfileSegment, Provenance, ReceiverSpec
from app.services.coexistence import reference_scenario
from app.services.multiband_study import MultiBandStudy, bundle, from_legacy

CASES = ("T0R0", "T1R0", "T0R1", "T1R1")
BASELINES = ("offR0", "offR1")
PATHS = (("shoulder", "passband"), ("main", "skirt"), ("shoulder", "skirt"))


def studies() -> dict[str, MultiBandStudy]:
    """Keep the A and B orbits in all arms. Only B's emission and A's filter change."""
    base = from_legacy(reference_scenario("out_of_band"))
    a, b = base.scenario.emissions
    rx, = base.scenario.receivers
    rect = EmissionSpec(
        emission_id=b.emission_id, system_id=b.system_id, satellite_id=b.satellite_id,
        channel=b.channel, total_power_dbm=b.total_power_dbm,
        provenance=Provenance(source="out_of_band B without shoulders"),
    )
    # Mirror the synthetic shoulder width and attenuation on both sides of A.
    half = rx.bandwidth_hz / 2
    outer = half + b.shoulder_width_hz
    response = tuple(
        ProfileSegment(offset_low_hz=lo, offset_high_hz=hi, attenuation_db=db)
        for lo, hi, db in ((-outer, -half, b.shoulder_attenuation_db),
                           (-half, half, 0), (half, outer, b.shoulder_attenuation_db))
    )
    source = Provenance(source="synthetic symmetric skirts matching B shoulder parameters")
    skirt = ReceiverSpec(**dict(rx, response=response, provenance=source))
    result = {}
    for name, receiver in (("R0", rx), ("R1", skirt)):
        for tx, sources in (("off", (a,)), ("T0", (a, rect)), ("T1", (a, b))):
            scenario = dict(base.scenario, emissions=sources, receivers=(receiver,))
            result[tx + name] = MultiBandStudy(**dict(base, scenario=scenario))
    return result


def paired_rows(runs: dict) -> list[dict]:
    """Fail on mismatched timestamps, geometry or references instead of dropping observations."""
    rows = []
    steps = runs["T0R0"]["study"]["steps"]
    if any(len(data["samples"]) != steps for data in runs.values()):
        raise ValueError("incomplete time series")
    timeline = zip(*(data["samples"] for data in runs.values()), strict=True)
    for index, samples in enumerate(timeline):
        group = dict(zip(runs, samples))
        ref = group["T0R0"]
        valid = ref["status"] == "valid"
        both = valid and "system_b" in ref["visible_emission_ids"]
        for case, sample in group.items():
            baseline = group["off" + case[-2:]]
            for field in ("timestamp", "link_id", "status", "signal_mw"):
                if sample[field] != ref[field]:
                    raise ValueError(f"{case}: unpaired {field}")
            if sample["noise_mw"] != baseline["noise_mw"] or sample["status"] not in (
                "valid", "target_not_visible"
            ):
                raise ValueError(f"{case}: unexpected noise or status")
            geometry = ref["geometry_by_satellite"]
            if case in BASELINES:
                geometry = {"system_a": geometry["system_a"]}
            if sample["geometry_by_satellite"] != geometry:
                raise ValueError(f"{case}: geometry changed")
            row = {"case": case, "baseline": "off" + case[-2:],
                   "elapsed_s": runs[case]["study"]["step_sec"] * index,
                   "both_visible_in_active_arms": both}
            for field in ("timestamp", "link_id", "status", "equivalent_bandwidth_hz", "signal_mw",
                          "noise_mw", "interference_mw", "interference_dbm", "sinr_db"):
                row[field] = sample[field]
            row["baseline_sinr_db"] = baseline["sinr_db"]
            row["drop_db"] = None
            parts = {}
            for component, region in PATHS:
                parts[f"{component}_{region}_mw"] = math.fsum(
                    c["power_mw"] for c in sample["contributions"]
                    if c["component"] == component and c["region"] == region
                ) if valid else None
            if valid:
                total = row["interference_mw"]
                if (case in BASELINES or case == "T0R0" or not both) and total != 0:
                    raise ValueError(f"{case}: unexpected interference in zero control")
                if not math.isclose(math.fsum(parts.values()), total, rel_tol=1e-12):
                    raise ValueError(f"{case}: contributions do not sum to total")
                row["drop_db"] = baseline["sinr_db"] - sample["sinr_db"]
                expected = 10 * math.log10(1 + total / sample["noise_mw"])
                if not math.isclose(row["drop_db"], expected, abs_tol=1e-10):
                    raise ValueError(f"{case}: inconsistent baseline")
            rows.append({**row, **parts})
    return rows


def summarize(rows: list[dict]) -> list[dict]:
    summary = []
    for case in CASES:
        all_rows = [r for r in rows if r["case"] == case]
        valid = [r for r in all_rows if r["status"] == "valid"]
        paired = [r for r in valid if r["both_visible_in_active_arms"]]
        if not paired:
            raise ValueError("no common visibility interval")
        peak = max(paired, key=lambda r: r["drop_db"])
        summary.append({
            "case": case, "baseline": peak["baseline"], "samples": len(all_rows),
            "valid": len(valid), "both_visible": len(paired),
            "both_visible_fraction": len(paired) / len(all_rows),
            "valid_median_drop_db": median(r["drop_db"] for r in valid),
            "paired_median_drop_db": median(r["drop_db"] for r in paired),
            "paired_max_drop_db": peak["drop_db"],
            "first_max_timestamp": peak["timestamp"],
            "paired_median_interference_mw": median(r["interference_mw"] for r in paired),
        })
    return summary


def write_csv(path, rows):
    with path.open("x", encoding="utf-8", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=rows[0].keys(), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def run(output: Path, plot=False):
    runs = {name: bundle(study) for name, study in studies().items()}
    rows = paired_rows(runs)
    summary = summarize(rows)
    output.mkdir(parents=True, exist_ok=False)
    for case, data in runs.items():
        (output / f"{case}.json").write_text(
            json.dumps(data, ensure_ascii=False, allow_nan=False, indent=2) + "\n", encoding="utf-8"
        )
    write_csv(output / "samples.csv", rows)
    write_csv(output / "summary.csv", summary)
    if plot:
        plot_results(output / "sinr.png", rows, summary)
    # Hash the actual working files, including uncommitted model changes.
    root = Path(__file__).resolve().parents[1]
    sources = [Path(__file__).resolve(), root / "app/models/multiband.py"]
    sources += [root / "app/services" / f"{name}.py" for name in (
        "coexistence", "multiband_study", "multiband", "orbit", "propagation",
        "emission_spectrum", "receiver_filter", "spectral_coupling",
    )]
    manifest = {
        "experiment": "E3-E4-synthetic-v1", "reference": "from_legacy(out_of_band)",
        "model_version": runs["T0R0"]["study"]["model_version"],
        "source_sha256": {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                          for p in sources},
        "file_sha256": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(output.iterdir())},
    }
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return summary


def plot_results(path, rows, summary):
    """Optional Chinese figure. CSV and JSON generation require no plotting packages."""
    from matplotlib import font_manager, rc_context
    from matplotlib.figure import Figure

    fonts = {f.name for f in font_manager.fontManager.ttflist}
    font = next((name for name in ("Microsoft YaHei", "Noto Sans CJK SC", "SimHei", "PingFang SC")
                 if name in fonts), None)
    if not font:
        raise RuntimeError("Install a Chinese font such as Noto Sans CJK SC, or omit --plot")
    colors = ["#66768b", "#067b73", "#c5571a", "#394cb2"]
    labels = ["T0R0  双矩形", "T1R0  仅发射谱肩", "T0R1  仅通带外响应", "T1R1  两项同时存在"]
    with rc_context({"font.family": font, "axes.unicode_minus": False,
                     "text.color": "#192d49", "axes.labelcolor": "#334961",
                     "xtick.color": "#45596e", "ytick.color": "#45596e"}):
        fig = Figure(figsize=(12, 5.7), dpi=180)
        ax, bars = fig.subplots(1, 2, gridspec_kw={"width_ratios": [1.5, 1]})
        fig.subplots_adjust(left=.075, right=.965, bottom=.23, top=.75, wspace=.27)
        fig.text(.035, .9, "跨频段共存下的 SINR 降幅", fontsize=18, weight="bold")
        fig.text(.035, .828, "双星合成场景    /    各组与同一接收机、同一时刻关闭 B 发射的结果配对", fontsize=11)
        for panel in (ax, bars):
            panel.spines[:].set_visible(False)
            panel.set_axisbelow(True)
            panel.tick_params(length=0, pad=7)
        ax.grid(axis="y", color="#dfe6ef")
        bars.grid(axis="x", color="#dfe6ef")
        ax.set(xlabel="距历元时间（秒）", ylabel="SINR 降幅（dB）")
        bars.set_xlabel("共同可见时的 SINR 降幅（dB）")
        for i, (case, item) in enumerate(zip(CASES, summary)):
            valid = [r for r in rows if r["case"] == case and r["status"] == "valid"]
            ax.plot([r["elapsed_s"] for r in valid], [r["drop_db"] for r in valid],
                    color=colors[i], label=labels[i], linestyle="--" if i == 2 else "-",
                    marker="os^D"[i], markersize=3.7, linewidth=1.8)
            mid, peak = item["paired_median_drop_db"], item["paired_max_drop_db"]
            bars.barh(i, mid, color=colors[i], height=.43)
            bars.scatter(peak, i, color=colors[i], marker="D", s=30, clip_on=False)
            bars.annotate(f"{mid:.4f} / {peak:.4f}", (peak, i), xytext=(8, 0),
                          textcoords="offset points", va="center", fontsize=9)
        ax.set_xticks([r["elapsed_s"] for r in valid[::2]])
        ax.legend(frameon=False, fontsize=9, loc="upper right")
        bars.set_yticks(range(4), CASES)
        bars.invert_yaxis()
        bars.set_xlim(0, 1.72 * max(s["paired_max_drop_db"] for s in summary))
        bars.set_title("条形为中位数，菱形为最大值", fontsize=10, loc="left", pad=10)
        counts = summary[0]
        caption = (f"双星共同可见 {counts['both_visible']} 点（右图）    ·    "
                   f"仅 A 可见 {counts['valid'] - counts['both_visible']} 点（降幅为零）    ·    "
                   f"A 不可见 {counts['samples'] - counts['valid']} 点（未计入统计）")
        fig.text(.035, .055, caption, fontsize=10, color="#45596e")
        fig.savefig(path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="New, unused directory")
    parser.add_argument("--plot", action="store_true", help="Also render PNG (matplotlib and CJK font)")
    args = parser.parse_args()
    for item in run(args.output, args.plot):
        print(item["case"], "median / max (dB):", item["paired_median_drop_db"], item["paired_max_drop_db"])
