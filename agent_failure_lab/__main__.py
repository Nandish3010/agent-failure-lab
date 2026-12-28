"""Compare deterministic LangGraph failures and their safeguards."""

import argparse
import json
from dataclasses import asdict

from . import DEFAULT_ORDER_ID, SCENARIOS, Result, run_scenario


def _describe(outcome: dict) -> str:
    return ", ".join(
        f"{key}={value if value is not None else 'pending'}" for key, value in outcome.items()
    )


def _print_run(result: Result, order_id: str | None, mode: str) -> None:
    print(f"{result.scenario} | {mode} mode", end="")
    if result.scenario == "order-timeout":
        print(f" | logical order {order_id or DEFAULT_ORDER_ID}", end="")
    print()
    for event in result.events:
        print(f"  {event}")
    if result.scenario == "order-timeout":
        print(f"Stored orders: {result.observed['orders']}")
    print(f"  Expected | {_describe(result.expected)}")
    print(f"  Observed | {_describe(result.observed)}")
    print("  PASS" if result.passed else "  FAIL")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--scenario", choices=("all", *SCENARIOS), help="default: compare all scenarios"
    )
    parser.add_argument(
        "--mode",
        choices=("compare", "unsafe", "safe", "idempotent"),
        help="default: compare both modes. A mode alone runs the original order demo.",
    )
    parser.add_argument("--order-id", help="logical order ID for order-timeout")
    parser.add_argument("--json", action="store_true", help="print an array of outcomes and events")
    parser.add_argument(
        "--check", action="store_true", help="exit 1 if an observed outcome differs from expected"
    )
    args = parser.parse_args()

    scenario = args.scenario
    if scenario is None:
        scenario = (
            "order-timeout"
            if args.mode in ("unsafe", "safe", "idempotent") or args.order_id is not None
            else "all"
        )
    if args.mode == "idempotent" and scenario != "order-timeout":
        parser.error("--mode idempotent applies only to order-timeout. Use --mode safe.")
    if args.order_id is not None and (scenario != "order-timeout" or not args.order_id.strip()):
        parser.error("--order-id must be nonempty and applies only to order-timeout")

    selected = SCENARIOS if scenario == "all" else (scenario,)
    mode = "safe" if args.mode == "idempotent" else args.mode
    modes = ("unsafe", "safe") if mode in (None, "compare") else (mode,)
    inputs = {"order_id": args.order_id} if args.order_id else {}
    results = [run_scenario(name, variant, **inputs) for name in selected for variant in modes]
    if args.json:
        print(
            json.dumps(
                [{**asdict(result), "passed": result.passed} for result in results], indent=2
            )
        )
    elif scenario == "all":
        print(f"{'SCENARIO':<16} {'MODE':<8} {'CHECK':<6} OBSERVED")
        for result in results:
            status = "PASS" if result.passed else "FAIL"
            print(
                f"{result.scenario:<16} {result.mode:<8} {status:<6} {_describe(result.observed)}"
            )
    else:
        for result in results:
            label = "idempotent" if args.mode == "idempotent" else result.mode
            _print_run(result, args.order_id, label)
    if args.check and any(not result.passed for result in results):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
