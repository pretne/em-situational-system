"""Run the three-satellite demo, or replay a saved configuration or result bundle."""

import argparse
import json
from pathlib import Path

from app.services.multiband_study import MultiBandStudy, bundle, demo_study


def read_study(path: Path) -> MultiBandStudy:
    data = json.loads(path.read_text(encoding="utf-8"))
    return MultiBandStudy.model_validate_json(json.dumps(data.get("study", data)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, help="Previous JSON bundle or standalone study configuration")
    parser.add_argument("--output", type=Path, required=True, help="New JSON file")
    args = parser.parse_args()
    study = read_study(args.input) if args.input else demo_study()
    result = bundle(study)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as output:
        json.dump(result, output, ensure_ascii=False, allow_nan=False, indent=2)
        output.write("\n")
    valid = sum(s["status"] == "valid" for s in result["samples"])
    print(f"{len(result['samples'])} samples, {valid} valid; saved {args.output}")


if __name__ == "__main__":
    main()
