"""Run the real EM download and import flow in an isolated local browser and server."""

import argparse
import csv
import hashlib
import json
import os
import socket
import tempfile
import threading
import time
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path

import uvicorn
from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data" / "thesis-coexistence"
PREVIOUS = DATA / "multiband-acceptance" / "em-multiband-visualization.json"
ARMS = DATA / "spectral-factorial-v1"
SIMULATE = "/api/v2/research/coexistence/simulate"


def check(condition, message):
    if not condition:
        raise ValueError(message)


@contextmanager
def local_em():
    # Standalone process only. Keep EM's startup jobs and experiment store out of user data.
    with tempfile.TemporaryDirectory() as temp, socket.socket() as sock:
        os.environ.update(DATABASE_URL="sqlite:///:memory:", DATA_DIR=temp,
                          STATIC_DIR=str(ROOT / "frontend" / "static"))
        from app.main import app, sim_manager

        sim_manager.load_scenario(ROOT / "data" / "scenarios" / "civil_multiband_v1.json")
        sock.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{sock.getsockname()[1]}/static/coexistence.html#multiband"
        server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="warning"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 20
            while not server.started:
                check(thread.is_alive() and time.monotonic() < deadline, "EM startup failed")
                time.sleep(0.05)
            yield url
        finally:
            server.should_exit = True
            thread.join(timeout=10)


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def simulate(page, action, study=None):
    with page.expect_response(lambda r: r.url.endswith(SIMULATE) and r.request.method == "POST") as event:
        action()
    response = event.value
    check(response.status == 200, f"simulation failed: HTTP {response.status}")
    if study is not None:
        check(response.request.post_data_json == study, "submitted configuration differs from input")
    expect(page.locator("#mb-save")).to_be_enabled()
    expect(page.locator("#mb-output")).to_be_visible()
    return response.json()


def import_file(page, path):
    with page.expect_file_chooser() as chooser:
        page.locator("#mb-import").click()
    body = simulate(page, lambda: chooser.value.set_files(path), read(path)["study"])
    expect(page.locator("#mb-source option:checked")).to_have_text(path.name)
    return body


def download(page, folder, response):
    with page.expect_download() as event:
        page.locator("#mb-save").click()
    download = event.value
    check(download.suggested_filename == "em-multiband.json", "unexpected download name")
    folder.mkdir()
    path = folder / download.suggested_filename
    download.save_as(path)
    check(read(path) == response, "download does not match simulation response")
    return path


def display(page, samples):
    """Read the visible indicators, including the last two unavailable frames."""
    slider = page.locator("#mb-time")
    slider.press("Home")
    frames = []
    for i, sample in enumerate(samples):
        if i:
            slider.press("ArrowRight")
        expect(slider).to_have_value(str(i))
        frame = page.locator(".mb-facts strong").all_text_contents()
        total = sample["interference_mw"]
        power = "—" if total is None else "0 mW" if total == 0 else f"{sample['interference_dbm']:.3f}"
        sinr = sample["sinr_db"]
        quality = "—" if sinr is None else f"{sinr:.4f}"
        state = {"valid": "正常接收", "target_not_visible": "目标不可见"}[sample["status"]]
        check(frame[:3] == [state, power, quality], f"incorrect readout at {i}: {frame}")
        frames.append(frame)
    return frames


def roundtrip(page, case, url, out):
    folder = out / case
    folder.mkdir()
    demo = simulate(page, lambda: page.goto(url))
    expect(page.locator("#mb-source")).to_have_value("demo")
    if case == "current":
        initial = simulate(page, lambda: page.locator("#mb-source").select_option("current"))
    elif case == "demo":
        initial = simulate(page, lambda: page.locator("#mb-run").click(), demo["study"])
    else:
        initial = import_file(page, ARMS / f"{case}.json")
    source = PREVIOUS if case in ("current", "demo") else ARMS / f"{case}.json"
    check(initial["samples"] == read(source)["samples"], f"{case}: prior sample mismatch")
    first = download(page, folder / "before", initial)
    sha = digest(first)
    frames = display(page, initial["samples"])
    # Clear the previous JS state before re-importing the actual browser download.
    simulate(page, lambda: page.reload())
    replay = import_file(page, first)
    second = download(page, folder / "after", replay)
    check(display(page, replay["samples"]) == frames, f"{case}: readout changed")
    check(sha == digest(first), "input file changed")
    before, after = read(first), read(second)
    check(before == after, f"{case}: JSON changed")
    check(sha == digest(second), f"{case}: non-identical bytes")
    records = []
    for a, b in zip(before["samples"], after["samples"], strict=True):
        record = dict(case=case, timestamp=a["timestamp"], link_id=a["link_id"],
                      status=a["status"], sample_equal=a == b)
        for field in ("signal_mw", "noise_mw", "interference_mw", "interference_dbm", "sinr_db"):
            record[field] = a[field]
            record["abs_delta_" + field] = None if a[field] is None else abs(a[field] - b[field])
        records.append(record)
    return records, dict(
        case=case, original=source.relative_to(ROOT).as_posix(), original_samples_equal=True,
        before=first.relative_to(out).as_posix(), after=second.relative_to(out).as_posix(),
        sha256_before=sha, sha256_after=digest(second), size_bytes=first.stat().st_size,
        import_post_body_matches_study=True, import_http_status=200, display_equal=True,
        samples=len(records), valid=sum(r["status"] == "valid" for r in records),
        nonzero=sum((r["interference_mw"] or 0) > 0 for r in records),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="A new, unused folder")
    parser.add_argument("--channel", default="msedge", choices=("msedge", "chrome"))
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=False)
    results, rows, errors = [], [], []
    with local_em() as url, sync_playwright() as pw:
        browser = pw.chromium.launch(channel=args.channel, headless=True)
        manifest = dict(browser=args.channel, version=browser.version, headless=True,
                        playwright=version("playwright"), page="/static/coexistence.html#multiband",
                        endpoint=SIMULATE, cases=results)
        try:
            for case in ("demo", "current", "T0R0", "T1R0", "T0R1", "T1R1", "offR0", "offR1"):
                page = browser.new_page(accept_downloads=True, viewport={"width": 1440, "height": 1050})
                page.on("pageerror", lambda error: errors.append(str(error)))
                records, result = roundtrip(page, case, url, args.output)
                page.close()
                check(not errors, f"{case}: page errors {errors}")
                results.append(result)
                rows.extend(records)
                print(case, result["samples"], result["sha256_before"], flush=True)
        finally:
            browser.close()
    with (args.output / "comparison.csv").open("x", encoding="utf-8", newline="") as out:
        writer = csv.DictWriter(out, fieldnames=rows[0].keys(), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    (args.output / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
