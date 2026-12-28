"""Compare deterministic LangGraph failures and their safeguards."""

import argparse
import json
from dataclasses import asdict

from .examples import SCENARIOS, run_scenario
from .examples.result import Result


def _describe(outcome: dict) -> str:
    return ", ".join(
        f"{key}={value if value is not None else 'pending'}" for key, value in outcome.items()
    )


def _print_run(result: Result) -> None:
    print(f"{result.scenario} | {result.mode} mode")
    for event in result.events:
        print(f"  {event}")
    print(f"  Expected | {_describe(result.expected)}")
    print(f"  Observed | {_describe(result.observed)}")
    print("  PASS" if result.passed else "  FAIL")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--scenario", choices=("all", *SCENARIOS), default="all", help="default: all"
    )
    parser.add_argument(
        "--mode", choices=("compare", "unsafe", "safe"), default="compare", help="default: compare"
    )
    parser.add_argument("--json", action="store_true", help="print an array of outcomes and events")
    parser.add_argument(
        "--check", action="store_true", help="exit 1 if an observed outcome differs from expected"
    )
    args = parser.parse_args()

    selected = SCENARIOS if args.scenario == "all" else (args.scenario,)
    modes = ("unsafe", "safe") if args.mode == "compare" else (args.mode,)
    results = [run_scenario(name, variant) for name in selected for variant in modes]
    if args.json:
        print(
            json.dumps(
                [{**asdict(result), "passed": result.passed} for result in results], indent=2
            )
        )
    elif args.scenario == "all":
        print(f"{'SCENARIO':<16} {'MODE':<8} {'CHECK':<6} OBSERVED")
        for result in results:
            status = "PASS" if result.passed else "FAIL"
            print(
                f"{result.scenario:<16} {result.mode:<8} {status:<6} {_describe(result.observed)}"
            )
    else:
        for result in results:
            _print_run(result)
    if args.check and any(not result.passed for result in results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
