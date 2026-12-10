"""Run the civil coexistence benchmark and prepare blinded manual tasks."""

import argparse
import csv
import hashlib
import json
import math
from dataclasses import dataclass
from pathlib import Path
from statistics import mean
from time import perf_counter

from dotenv import load_dotenv
from pydantic import ValidationError

from app.models.coexistence import CoexistenceDraftRequest, CoexistenceScenario, parameter_matches, scenario_parameter
from app.services.coexistence import reference_scenario, run_study
from app.services.coexistence_workflow import (
    INSTRUCTIONS,
    MAX_ATTEMPTS,
    MAX_OUTPUT_TOKENS,
    TEMPERATURE,
    assess_run,
    configure_study,
    fixed_parameter_issues,
    generate_study_config,
    study_task,
)
from app.services.llm_gateway import llm_config_from_env


ROOT = Path(__file__).resolve().parents[2]
CASES = ("reference", "co_channel", "adjacent", "out_of_band")
METHODS = ("llm_direct", "llm_validated", "llm_feedback")
FORMAL_CASES = ROOT / "data" / "thesis-coexistence" / "formal_cases_v1.json"
SCORES = ("first_schema_valid", "final_schema_valid", "first_case_met", "case_met", "first_full_task_met", "full_task_met", "executed",
          "first_parameter_accuracy", "parameter_accuracy", "generation_sec", "validation_sec", "simulation_sec")


@dataclass(frozen=True)
class BenchmarkCase:
    id: str
    category: str
    request: CoexistenceDraftRequest
    reference: CoexistenceScenario
    score: dict


def _leaf_paths(value: dict, prefix=""):
    for key, item in value.items():
        path = f"{prefix}.{key}" if prefix else key
        if isinstance(item, dict):
            yield from _leaf_paths(item, path)
        else:
            yield path


def _smoke_cases():
    for case in CASES:
        for steps, step_sec, power in ((15, 20, 30), (12, 15, 28)):
            raw = reference_scenario(case).model_dump()
            raw.update(steps=steps, step_sec=step_sec)
            raw["desired"]["power_dbm"] = power
            other = raw["other"]
            prompt = f"合成民用低轨下行仿真。A 使用低窗口中心 12 GHz、带宽 50 MHz、总功率 {power} dBm，不启用肩部。"
            prompt += "A 的肩部衰减占位值为 30 dB。接收站使用方便观察的站址，优先赤道原点。"
            prompt += f"采样 {steps} 次，间隔 {step_sec} 秒。"
            if other:
                channel = other["channel"]
                window = "高窗口" if channel["band"] == "upper" else "低窗口"
                prompt += f"B 在{window}的中心为 {channel['center_mhz']/1000:g} GHz，带宽 50 MHz，总功率 30 dBm。"
                prompt += f"每侧肩部宽 {other['shoulder_width_mhz']:g} MHz，功率谱密度低于主信道 30 dB。"
            else:
                prompt += "只开启系统 A。"
            score = {path: scenario_parameter(raw, path) for path in _leaf_paths(raw) if not path.startswith("receiver_")}
            yield BenchmarkCase(f"{case}-{steps}", "smoke", CoexistenceDraftRequest(prompt=prompt, expected_case=case),
                                CoexistenceScenario.model_validate(raw), score)


def load_cases(suite: str) -> list[BenchmarkCase]:
    if suite == "smoke":
        return list(_smoke_cases())
    definitions = json.loads(FORMAL_CASES.read_text(encoding="utf-8-sig"))
    cases = []
    for row in definitions:
        raw = reference_scenario(row["case"]).model_dump()
        for path, value in row["overrides"].items():
            parent, _, key = path.rpartition(".")
            scenario_parameter(raw, path)
            (scenario_parameter(raw, parent) if parent else raw)[key] = value
        reference = CoexistenceScenario.model_validate(raw)
        score = {path: scenario_parameter(raw, path) for path in row["score"]}
        request = CoexistenceDraftRequest(prompt=row["prompt"], expected_case=row["case"],
                                          fixed_parameters={path: score[path] for path in row["locks"]})
        if not score or assess_run(reference, run_study(reference), request.expected_case):
            raise ValueError(f"invalid formal reference: {row['id']}")
        cases.append(BenchmarkCase(row["id"], row["category"], request, reference, score))
    if not cases or len({case.id for case in cases}) != len(cases):
        raise ValueError("formal case IDs must be unique and nonempty")
    return cases


def _parameter_accuracy(expected: dict, draft) -> float:
    correct = 0
    for path, value in expected.items():
        try:
            correct += parameter_matches(value, scenario_parameter(draft, path))
        except KeyError:
            continue
    return correct / len(expected)


def simulated_generator(reference):
    def generate(_instructions, task):
        parsed = json.loads(task)
        codes = {issue["code"] for issue in parsed.get("feedback", [])}
        candidate = reference.model_dump()
        if not codes:
            candidate["steps"] = 0
        elif "desired_not_visible" not in codes:
            candidate["receiver_latitude_deg"] = 75.0
        return {"mode": "simulated", "model": "scripted-failure-sequence", "answer": json.dumps(candidate)}

    return generate


def _write_csv(path, rows):
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def _write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def _dataset_id(cases):
    contents = [{"id": case.id, "category": case.category, "task": study_task(case.request),
                 "reference": case.reference.model_dump(), "score": case.score} for case in cases]
    return hashlib.sha256(json.dumps(contents, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def write_manual_packet(output: Path, cases: list[BenchmarkCase]):
    output.mkdir(parents=True, exist_ok=True)
    dataset = _dataset_id(cases)
    _write_json(output / "tasks.json", {"dataset_sha256": dataset, "tasks": [
        {"case_id": case.id, **study_task(case.request)} for case in cases
    ]})
    _write_json(output / "scenario_schema.json", CoexistenceScenario.model_json_schema())
    _write_json(output / "submission_template.json", {"dataset_sha256": dataset, "submissions": [
        {"case_id": case.id, "participant": "", "elapsed_sec": None, "draft": None} for case in cases
    ]})


def _load_manual_results(path: Path | None, cases: list[BenchmarkCase]) -> list[dict]:
    if path is None:
        return []
    payload = json.loads(path.read_text(encoding="utf-8-sig"))
    if payload.get("dataset_sha256") != _dataset_id(cases):
        raise ValueError("manual submissions use a different dataset")
    ids = {case.id for case in cases}
    seen = set()
    for row in payload["submissions"]:
        case_id, participant, seconds = row["case_id"], row["participant"], row["elapsed_sec"]
        if case_id not in ids or not isinstance(participant, str) or not participant.strip():
            raise ValueError("manual submission requires a known case ID and participant code")
        if type(seconds) not in {int, float} or not math.isfinite(seconds) or seconds <= 0:
            raise ValueError("manual elapsed_sec must be a finite positive number")
        if (case_id, participant) in seen or not isinstance(row["draft"], (dict, type(None))):
            raise ValueError("manual submission is duplicated or draft is neither an object nor null")
        seen.add((case_id, participant))
    return payload["submissions"]


def _reference_trace(case_id, study):
    for sample in study["samples"]:
        for contribution in sample["contributions"] or [None]:
            yield {"case_id": case_id, "timestamp": sample["timestamp"], "link_id": sample["link_id"],
                   "sinr_db": sample["sinr_db"], "interference_dbm": sample["interference_dbm"],
                   **{key: (contribution or {}).get(key) for key in (
                       "source", "receiver", "source_band", "receiver_band", "component", "low_mhz", "high_mhz", "power_mw")}}


def _case_row(case, repeat, method, first, final, history, participant=""):
    first_accuracy = _parameter_accuracy(case.score, first["draft"])
    final_accuracy = _parameter_accuracy(case.score, final["draft"])
    return {"case_id": case.id, "category": case.category, "repeat": repeat, "method": method, "participant": participant,
            "model": final.get("model"), "mode": final["mode"], "first_mode": first["mode"],
            "first_schema_valid": first["schema_valid"], "final_schema_valid": final["schema_valid"],
            "first_case_met": first["case_met"], "case_met": final["case_met"], "executed": final["executed"],
            "first_full_task_met": first["case_met"] and first_accuracy == 1, "full_task_met": final["case_met"] and final_accuracy == 1,
            "attempts": len(history), "first_parameter_accuracy": first_accuracy, "parameter_accuracy": final_accuracy,
            **{key: sum(item[key] for item in history) if all(item[key] is not None for item in history) else None
               for key in ("generation_sec", "validation_sec", "simulation_sec")},
            "issue_codes": ",".join(item["code"] for item in final["issues"])}


def _manual_attempt(case, draft, elapsed, mode):
    attempt = {"draft": draft, "mode": mode, "generation_sec": elapsed, "validation_sec": None,
               "simulation_sec": 0.0, "schema_valid": False, "case_met": False, "executed": False, "issues": []}
    try:
        scenario = CoexistenceScenario.model_validate(draft)
    except ValidationError:
        attempt["issues"] = [{"code": "invalid_manual_draft"}]
        return attempt, None
    started = perf_counter()
    study = run_study(scenario)
    issues = assess_run(scenario, study, case.request.expected_case)
    issues.extend(fixed_parameter_issues(draft, case.request.fixed_parameters))
    attempt.update(schema_valid=True, executed=True, simulation_sec=perf_counter() - started, case_met=not issues, issues=issues)
    return attempt, study


def _paired_attempts(case, repeat, generate):
    started = perf_counter()
    initial = generate(INSTRUCTIONS, json.dumps(study_task(case.request), ensure_ascii=False))
    common = (initial, perf_counter() - started)
    for method in METHODS:
        request = case.request.model_copy(update={"method": method})
        result = configure_study(request, generate, initial=common)
        history = result["attempts"]
        study = result.pop("simulation")
        result["sample_count"] = len(study["samples"]) if study else 0
        yield (_case_row(case, repeat, method, history[0], history[-1], history),
               {"case_id": case.id, "repeat": repeat, "prompt": request.prompt, **result})


def _summaries(rows, mode):
    for method in ("manual_reference", "manual_measured", *METHODS):
        group = [row for row in rows if row["method"] == method]
        if not group:
            continue
        is_model = method in METHODS
        available = [row for row in group if row["first_mode"] == mode and row["mode"] == mode] if is_model else group
        yield {"method": method, "mode": mode if is_model else group[0]["mode"], "n": len(group),
               "first_model_responses": sum(row["first_mode"] == mode for row in group) if is_model else None,
               "completed_model_runs": len(available) if is_model else None,
               "full_task_met_among_completed": mean(row["full_task_met"] for row in available) if available and is_model else None,
               **{key: mean(row[key] for row in group if row[key] is not None)
                  if any(row[key] is not None for row in group) else None for key in SCORES}}


def run_benchmark(output: Path, mode: str, repeats: int, manual_times: dict, *,
                  suite="smoke", manual_results: Path | None = None):
    cases = load_cases(suite)
    submitted = _load_manual_results(manual_results, cases)
    output.mkdir(parents=True, exist_ok=True)
    rows, details, trace = [], [], []
    blocked = None
    blocked_provider_code = None
    for case in cases:
        ref, manual_study = _manual_attempt(case, case.reference.model_dump(), manual_times.get(case.id), "reviewed_reference")
        rows.append(_case_row(case, 1, "manual_reference", ref, ref, [ref]))
        trace.extend(_reference_trace(case.id, manual_study))
        for row in submitted:
            if row["case_id"] == case.id:
                manual, _ = _manual_attempt(case, row["draft"], row["elapsed_sec"], "measured_submission")
                rows.append(_case_row(case, 1, "manual_measured", manual, manual, [manual], row["participant"]))
        generate = simulated_generator(case.reference) if mode == "simulated" else generate_study_config
        for repeat in range(1, repeats + 1):
            for row, detail in _paired_attempts(case, repeat, generate):
                rows.append(row)
                details.append(detail)
                if mode == "online" and row["issue_codes"] in {"http_401", "http_403"}:
                    blocked = row["issue_codes"]
                    blocked_provider_code = detail["attempts"][-1]["issues"][0].get("provider_code")
            if blocked:
                break
        if blocked:
            break
    _write_csv(output / "cases.csv", rows)
    _write_csv(output / "summary.csv", list(_summaries(rows, mode)))
    _write_csv(output / "physics_trace.csv", trace)
    _write_json(output / "attempts.json", details)
    _write_json(output / "manifest.json", {"suite": suite, "mode": mode, "repeats": repeats, "cases": len(cases),
                "completed": blocked is None, "blocked_by": blocked,
                "blocked_provider_code": blocked_provider_code,
                "dataset_sha256": _dataset_id(cases), "instructions_sha256": hashlib.sha256(INSTRUCTIONS.encode()).hexdigest(),
                "requested_model": llm_config_from_env().model if mode == "online" else None,
                "temperature": TEMPERATURE, "max_output_tokens": MAX_OUTPUT_TOKENS, "max_attempts": MAX_ATTEMPTS,
                "paired_initial_response": True, "numeric_absolute_tolerance": 1e-6,
                "measured_manual_submissions": len(submitted)})
    return blocked


def main():
    load_dotenv(ROOT / "backend" / ".env", override=False)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("online", "simulated", "manual-packet"), required=True)
    parser.add_argument("--suite", choices=("smoke", "formal"), default="smoke")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--manual-results", type=Path, help="Completed submission JSON with original drafts and timing")
    parser.add_argument("--manual-times", type=Path, help="Legacy timing-only JSON for the smoke suite")
    args = parser.parse_args()
    if args.repeats < 1:
        parser.error("--repeats must be at least 1")
    if args.manual_times and args.suite != "smoke":
        parser.error("formal manual timing requires --manual-results")
    if args.mode == "online":
        config = llm_config_from_env()
        if not config.online or config.model.endswith(("/free", "/auto")) or config.model in {"auto", "openrouter/free"}:
            parser.error("online benchmark requires a configured provider and an explicit model ID")
    try:
        if args.mode == "manual-packet":
            write_manual_packet(args.output, load_cases(args.suite))
            return
        manual_times = json.loads(args.manual_times.read_text(encoding="utf-8-sig")) if args.manual_times else {}
        blocked = run_benchmark(args.output, args.mode, args.repeats, manual_times,
                                suite=args.suite, manual_results=args.manual_results)
        if blocked:
            parser.exit(2, f"Online benchmark stopped at {blocked}. Partial diagnostics saved to {args.output}.\n")
    except (KeyError, OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
