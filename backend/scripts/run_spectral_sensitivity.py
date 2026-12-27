"""Reproducible one-pass sensitivity checks for the synthetic EM civil examples."""

import argparse
import hashlib
import json
import math
from pathlib import Path
from statistics import median

from app.models.multiband import ProfileSegment, Provenance
from app.services.multiband_study import MultiBandStudy, bundle, demo_study
from scripts.run_spectral_factorial import studies, write_csv

LEVELS = (20, 30, 40)
PAPER = "https://arxiv.org/pdf/2210.11578#page=11"


def changed(model, **fields):
    """Revalidate whenever changing a frozen EM configuration."""
    return type(model).model_validate(dict(model, **fields))


def configure(base, emissions, receiver, longitude=0):
    scenario = changed(base.scenario, emissions=emissions, receivers=(receiver,))
    return changed(base, scenario=scenario, stations=(changed(base.stations[0], longitude=longitude),))


def wide_channel(base, gap_mhz):
    # Borrow just the 240 MHz width and (in the reference arm) the 10 MHz gap.
    # Both center frequencies, the shoulder and the filter are synthetic.
    source = Provenance(source=f"Synthetic, width 240 MHz from {PAPER}, "
                               "centers and filtering assumed")
    a, b = base.scenario.emissions
    a = changed(a, channel=changed(a.channel, center_hz=12025e6, bandwidth_hz=240e6),
                provenance=source)
    b = changed(b, channel=changed(b.channel, center_hz=a.channel.center_hz + (240 + gap_mhz) * 1e6,
                                  bandwidth_hz=240e6),
                shoulder_width_hz=20e6, provenance=Provenance(
                    source=f"{source.source}, gap {gap_mhz} MHz (only 10 MHz from paper), synthetic shoulders"))
    response = tuple(ProfileSegment(offset_low_hz=lo * 1e6, offset_high_hz=hi * 1e6, attenuation_db=db)
                     for lo, hi, db in ((-140, -120, 30), (-120, 120, 0), (120, 140, 30)))
    receiver = changed(base.scenario.receivers[0], center_hz=a.channel.center_hz,
                       bandwidth_hz=240e6, response=response, provenance=source)
    return configure(base, (a, b), receiver)


def cases() -> dict[str, MultiBandStudy]:
    demo = demo_study()
    a, b, c = demo.scenario.emissions
    rx = demo.scenario.receivers[0]
    result = {"abc": demo}
    for name, changes in (
        ("b170", {"shoulder_width_hz": 170e6}), ("b175", {"shoulder_width_hz": 175e6}),
        ("b20db", {"shoulder_attenuation_db": 20}), ("b40db", {"shoulder_attenuation_db": 40}),
    ):
        result["abc_" + name] = configure(demo, (a, changed(b, **changes), c), rx)
    result["abc_c70"] = configure(demo, (a, b, changed(c, shoulder_width_hz=70e6)), rx)

    base = studies()["T1R1"]
    a, b = base.scenario.emissions
    rx = base.scenario.receivers[0]
    for tx_db in LEVELS:
        for rx_db in LEVELS:
            response = tuple(changed(s, attenuation_db=rx_db) if s.attenuation_db else s
                             for s in rx.response)
            receiver = changed(rx, response=response, provenance=Provenance(
                source="Synthetic 200 MHz symmetric skirts; attenuation varied independently"))
            result[f"tx{tx_db}_rx{rx_db}"] = configure(
                base, (a, changed(b, shoulder_attenuation_db=tx_db)), receiver)
    for lon in (-2, 2):
        result[f"lon{lon:+d}"] = configure(base, (a, b), rx, lon)
    for gap in (10, 20, 40):
        result[f"wide_gap{gap}"] = wide_channel(base, gap)
    return result


def compare(name, run, baseline):
    samples = run["samples"]
    if len(samples) != run["study"]["steps"]:
        raise ValueError(f"{name}: incomplete time series")
    expected_ids = {e["emission_id"] for e in run["study"]["scenario"]["emissions"]}
    for index, (s, ref) in enumerate(zip(samples, baseline["samples"], strict=True)):
        if any(s[k] != ref[k] for k in ("timestamp", "link_id", "status", "signal_mw", "noise_mw")):
            raise ValueError(f"{name}: mismatched baseline at {index}")
        valid = s["status"] == "valid"
        if not valid and s["status"] != "target_not_visible":
            raise ValueError(f"{name}: unexpected status {s['status']}")
        row = dict(case=name, elapsed_s=index * run["study"]["step_sec"],
                   all_visible=set(s["visible_emission_ids"]) == expected_ids,
                   off_sinr_db=ref["sinr_db"], drop_db=None, b_mw=None, c_mw=None, b_share_pct=None)
        for key in ("timestamp", "link_id", "status", "signal_mw", "noise_mw", "equivalent_bandwidth_hz",
                    "interference_mw", "interference_dbm", "sinr_db"):
            row[key] = s[key]
        if valid:
            total = s["interference_mw"]
            by_source = s["by_emission_mw"]
            if ref["interference_mw"] != 0 or not math.isclose(math.fsum(by_source.values()), total):
                raise ValueError(f"{name}: inconsistent power balance")
            drop = ref["sinr_db"] - s["sinr_db"]
            if not math.isclose(drop, 10 * math.log10(1 + total / s["noise_mw"]), abs_tol=1e-10):
                raise ValueError(f"{name}: invalid SINR loss")
            row.update(drop_db=drop, b_mw=by_source["system_b"], c_mw=by_source.get("system_c"),
                       b_share_pct=by_source["system_b"] / total * 100 if total else None)
        yield row


def common_keys(records):
    # Compare only shared timestamps across sites, even when the visible windows differ.
    common = set.intersection(*(
        {(r["timestamp"], r["link_id"]) for r in group if r["all_visible"]}
        for group in records.values()
    ))
    if not common:
        raise ValueError("no shared visibility window")
    return common


def summarize(records, common, designs):
    for name, group in records.items():
        paired = [r for r in group if (r["timestamp"], r["link_id"]) in common]
        study = designs[name]
        a, b, *others = study.scenario.emissions
        rx = study.scenario.receivers[0]
        yield dict(case=name, station_lon_deg=study.stations[0].longitude,
                   channel_mhz=a.channel.bandwidth_hz / 1e6,
                   gap_mhz=(b.channel.edges[0] - a.channel.edges[1]) / 1e6,
                   b_shoulder_mhz=b.shoulder_width_hz / 1e6, b_attenuation_db=b.shoulder_attenuation_db,
                   c_shoulder_mhz=others[0].shoulder_width_hz / 1e6 if others else None,
                   rx_skirt_db=rx.response[0].attenuation_db if rx.response else None,
                   samples=len(group), valid=sum(r["status"] == "valid" for r in group),
                   all_visible=sum(r["all_visible"] for r in group), matched=len(paired),
                   first_b_share_pct=group[0]["b_share_pct"], first_drop_db=group[0]["drop_db"],
                   median_drop_db=median(r["drop_db"] for r in paired),
                   max_drop_db=max(r["drop_db"] for r in paired))


def run(output: Path, plot=False):
    output.mkdir(parents=True, exist_ok=False)
    records, controls, mapping = {}, {}, {}

    def save(key, study):
        data = bundle(study)
        (output / f"{key}.json").write_text(json.dumps(data, ensure_ascii=False, allow_nan=False,
                                                       indent=2) + "\n", encoding="utf-8")
        return data

    designs = cases()
    for name, study in designs.items():
        scenario = study.scenario
        off = changed(study, scenario=changed(scenario, emissions=(scenario.emissions[0],)))
        config = off.model_dump_json()
        if config not in controls:
            key = f"off_{len(controls) + 1}"
            controls[config] = key, save(key, off)
        mapping[name], baseline = controls[config]
        records[name] = list(compare(name, save(name, study), baseline))
    common = common_keys(records)
    summary = list(summarize(records, common, designs))
    write_csv(output / "summary.csv", summary)
    write_csv(output / "samples.csv", [r for group in records.values() for r in group])
    if plot:
        plot_results(output / "sensitivity.png", summary)
    manifest = {
        "experiment": "spectral-sensitivity-v1", "model_version": designs["abc"].model_version,
        "synthetic": True, "channel_size_reference": PAPER, "baseline_by_case": mapping,
        "paired_timestamps": sorted(t for t, _ in common),
        "script_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "file_sha256": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(output.iterdir())},
    }
    (output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return summary


def plot_results(path, summary):
    from matplotlib import font_manager, rc_context
    from matplotlib.figure import Figure

    installed = {f.name for f in font_manager.fontManager.ttflist}
    font = next((f for f in ("Microsoft YaHei", "Noto Sans CJK SC", "SimHei", "PingFang SC")
                 if f in installed), None)
    if not font:
        raise RuntimeError("Use a CJK font or omit --plot")
    stats = {r["case"]: r for r in summary}
    with rc_context({"font.family": font, "text.color": "#162e48", "axes.labelcolor": "#334961",
                     "axes.unicode_minus": False}):
        fig = Figure(figsize=(11, 5.3), dpi=170)
        bars, grid = fig.subplots(1, 2, gridspec_kw={"width_ratios": [1.2, 1]})
        fig.subplots_adjust(left=.15, right=.97, top=.74, bottom=.22, wspace=.38)
        fig.text(.04, .9, "合成过境实验   /   干扰贡献和链路性能对参数的敏感性", fontsize=16, weight="bold")
        bars.set_title("三星示例首个时刻的干扰功率占比", loc="left", pad=12)
        labels = ("B 谱肩 170 MHz", "B 谱肩 175 MHz", "默认参数", "B 衰减 40 dB",
                  "B 衰减 20 dB", "C 谱肩 70 MHz")
        keys = ("abc_b170", "abc_b175", "abc", "abc_b40db", "abc_b20db", "abc_c70")
        for y, key in enumerate(keys):
            share = stats[key]["first_b_share_pct"]
            bars.barh(y, share, color="#087c72", height=.67)
            bars.barh(y, 100-share, left=share, color="#435994", height=.67)
            for pos, value, source in ((share/2, share, "B"), ((100+share)/2, 100-share, "C")):
                if value > 16:
                    bars.text(pos, y, f"{source} {value:.1f}%", color="white", ha="center", va="center", fontsize=9)
        bars.set_yticks(range(len(labels)), labels)
        bars.invert_yaxis()
        bars.set_xlim(0, 100)
        bars.set_xlabel("B 与 C 合计（%）")
        bars.spines[:].set_visible(False)
        bars.tick_params(length=0)
        values = [[stats[f"tx{tx}_rx{rx}"]["median_drop_db"] for rx in LEVELS] for tx in LEVELS]
        grid.imshow(values, cmap="Blues", vmin=0)
        grid.set(xticks=range(3), yticks=range(3), xticklabels=LEVELS, yticklabels=LEVELS,
                 xlabel="接收机通带外衰减（dB）", ylabel="B 发射谱肩衰减（dB）")
        grid.set_title("双星 SINR 降幅中位数（dB）", pad=12)
        for y, line in enumerate(values):
            for x, val in enumerate(line):
                grid.text(x, y, f"{val:.5f}", ha="center", va="center",
                          color="white" if val > max(map(max, values))*.52 else "#102e47")
        grid.spines[:].set_visible(False)
        fig.text(.04, .05, f"左图每次只改变一项。右图采用所有实验共同可见的 {summary[0]['matched']} 个时刻，每组与同接收机无干扰基准配对。",
                 color="#435a71", fontsize=10)
        fig.savefig(path)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="New output directory")
    parser.add_argument("--plot", action="store_true", help="Render chart with Matplotlib and a CJK font")
    args = parser.parse_args()
    print(len(run(args.output, args.plot)), "active cases")
