"""Run the Dafny verification benchmarks without executing their programs."""

import argparse
from pathlib import Path

from dafny_agents.verification.benchmark_runner import (
    run_benchmarks,
    summarize_results,
    write_json_report,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--benchmark", metavar="ID", help="verify only this benchmark")
    parser.add_argument("--timeout", type=float, default=60, help="seconds per variant (default: 60)")
    parser.add_argument("--json-output", type=Path, metavar="PATH", help="write a new JSON report")
    args = parser.parse_args(argv)

    root = Path(__file__).resolve().parents[1]
    try:
        results = run_benchmarks(root, benchmark_id=args.benchmark, timeout=args.timeout)
        if args.json_output is not None:
            write_json_report(results, args.json_output)
    except (KeyError, OSError, TypeError, ValueError) as exc:
        parser.error(str(exc))

    for result in results:
        verdict = "MATCH" if result.matched else "MISMATCH"
        outcome = result.outcome
        status = str(outcome.status)
        if outcome.timeout_origin:
            status += f" ({outcome.timeout_origin})"
        print(
            f"{result.benchmark_id}/{result.variant_id}: "
            f"expected {result.expected_verification}, observed {status} "
            f"({outcome.raw.elapsed_seconds:.3f}s) [{verdict}]"
        )
        if outcome.raw.error:
            print(f"  {outcome.raw.error}")

    summary = summarize_results(results)
    print(f"\nEvaluated variants: {summary['total_variants']}")
    print(f"Verified: {summary['verified']}")
    print(f"Proof failures: {summary['verification_failed']}")
    print(f"Tool, syntax, or resolution errors: {summary['tool_syntax_resolution_errors']}")
    print(f"Timeouts: {summary['timeouts']}")
    print(f"Unknown outcomes: {summary['unknown']}")
    print(f"Matched expected outcomes: {summary['matched_expected']}/{summary['total_variants']}")
    print(f"Total verification runtime: {summary['total_verification_seconds']:.3f}s")
    return 0 if summary["matched_expected"] == summary["total_variants"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
