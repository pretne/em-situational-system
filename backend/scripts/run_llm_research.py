"""Run reproducible PCF-RAG ablations over offline scenarios and time offsets."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from dotenv import load_dotenv


BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))
load_dotenv(BACKEND_DIR / ".env", override=False)

from app.models.schemas import LLMResearchBenchmarkRequest
from app.services.llm_research import SUPPORTED_VARIANTS
from app.services.scenario_manager import SimulationManager


DEFAULT_SCENARIOS = ["demo_leo_v0.json", "tle_demo_v0.json", "real_data_demo_v0.json"]


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the PCF-RAG research benchmark.")
    parser.add_argument("--scenario", help="Backward-compatible single-scenario override.")
    parser.add_argument("--scenarios", nargs="+", default=DEFAULT_SCENARIOS)
    parser.add_argument("--offsets", nargs="+", type=int, default=[5, 60, 300])
    parser.add_argument("--variants", nargs="+", choices=SUPPORTED_VARIANTS)
    parser.add_argument("--repetitions", type=int, default=3)
    parser.add_argument("--token-budget", type=int, default=1800)
    parser.add_argument("--bootstrap-samples", type=int, default=2000)
    parser.add_argument("--seed", type=int, default=20260715)
    parser.add_argument("--online", action="store_true", help="Use the configured OpenAI-compatible provider.")
    parser.add_argument("--allow-dynamic-router", action="store_true", help="Mark openrouter/free or auto as exploratory.")
    parser.add_argument("--no-require-fixed-model", action="store_true")
    parser.add_argument("--no-persist", action="store_true")
    args = parser.parse_args()

    scenarios = [args.scenario] if args.scenario else args.scenarios
    offsets = sorted(set(max(0, value) for value in args.offsets))
    results = []
    for scenario in scenarios:
        for offset in offsets:
            manager = SimulationManager()
            manager.load_scenario(scenario)
            if offset:
                manager.step(offset)
            request = LLMResearchBenchmarkRequest(
                variants=args.variants or list(SUPPORTED_VARIANTS),
                repetitions=args.repetitions,
                allow_online_llm=args.online,
                persist_artifact=not args.no_persist,
                token_budget=args.token_budget,
                bootstrap_samples=args.bootstrap_samples,
                seed=args.seed,
                require_fixed_model=not args.no_require_fixed_model,
                allow_dynamic_router=args.allow_dynamic_router,
            )
            result = manager.llm_grounding_benchmark(request)
            results.append({
                "scenario": scenario,
                "offset_sec": offset,
                "benchmark_id": result["benchmark_id"],
                "status": result["status"],
                "exploratory_only": result["design"]["exploratory_only"],
                "target_link_id": result["reference"]["target_link_id"],
                "artifacts": result.get("artifacts", {}),
                "variant_summaries": result["variant_summaries"],
                "bootstrap_comparisons": result["bootstrap_comparisons"],
            })

    print(json.dumps({
        "method": "pcf_rag_v1",
        "seed": args.seed,
        "scenario_count": len(scenarios),
        "case_count": len(results),
        "results": results,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
