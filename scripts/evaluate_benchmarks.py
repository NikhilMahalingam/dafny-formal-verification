"""Compare formal verification and oracle fuzzing on trusted local benchmarks."""

import argparse
from pathlib import Path

from dafny_agents._benchmark_cli import (
    add_fuzzing_options, fuzzing_label, fuzzing_options, has_run_errors, print_fuzzing_summary,
)
from dafny_agents.evaluation.benchmark_evaluator import evaluate_benchmarks
from dafny_agents.fuzzing.benchmark_runner import write_report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_fuzzing_options(parser)
    parser.add_argument("--verification-timeout", type=float, help="proof timeout in seconds (default: 60)")
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[1]
    try:
        config, replay, recorded = fuzzing_options(args)
        timeout = args.verification_timeout
        if timeout is None:
            timeout = recorded.get("verification_timeout", 60)
        report = evaluate_benchmarks(
            root, benchmark_id=args.benchmark, config=config, verification_timeout=timeout, replay=replay,
        )
        if args.json_output is not None:
            write_report(report, args.json_output)
    except (KeyError, OSError, TypeError, ValueError) as exc:
        parser.error(str(exc))

    for row in report["results"]:
        verification = row["verification"]
        review = " [manual review]" if row["manual_review"] else ""
        print(
            f"{row['implementation']}: verification {verification['status']} "
            f"({verification['raw']['elapsed_seconds']:.3f}s); fuzzing {fuzzing_label(row)}{review}"
        )
    summary = report["summary"]
    print(f"\nVariants: {summary['total_variants']}")
    print(f"Verified: {summary['verified']}; proof failures: {summary['verification_failed']}")
    print(f"Verification input errors: {summary['verification_input_errors']}; unknown: {summary['verification_unknown']}")
    print_fuzzing_summary(summary)
    for approach, metrics in report["bug_detection"].items():
        print(f"Injected bugs detected by {approach}: {metrics['detected']}/{metrics['eligible']} "
              f"({len(metrics['unevaluated'])} unevaluated)")
    print("Incomplete proofs that failed verification and passed fuzzing: "
          f"{summary['incomplete_proofs_failed_verification_passed_fuzzing']}")
    print(f"Total verification runtime: {summary['total_verification_seconds']:.3f}s")
    print(f"Total evaluation runtime: {report['elapsed_seconds']:.3f}s")
    return int(has_run_errors(summary))


if __name__ == "__main__":
    raise SystemExit(main())
