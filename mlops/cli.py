"""Command line entry point for the ProcureAI MLOps readiness checks."""
from __future__ import annotations

import argparse
import json
import sys

from mlops.baseline import evaluate_group_median_baseline
from mlops.data import DatasetNotReady, audit_price_dataset, extract_price_observations


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="procureai-mlops")
    parser.add_argument("command", choices=("audit", "baseline"))
    args = parser.parse_args(argv)
    try:
        if args.command == "audit":
            result = audit_price_dataset()
        else:
            audit = audit_price_dataset()
            if not audit["ready_for_baseline"]:
                print(json.dumps(audit, indent=2, sort_keys=True))
                return 2
            result = evaluate_group_median_baseline(extract_price_observations())
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0
    except DatasetNotReady as exc:
        print(json.dumps({"ready_for_baseline": False, "error": str(exc)}, indent=2))
        return 2


if __name__ == "__main__":
    sys.exit(main())
