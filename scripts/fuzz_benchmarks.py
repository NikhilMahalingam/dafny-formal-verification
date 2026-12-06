"""Run oracle fuzzing on the manifest's trusted local Dafny benchmarks."""

import argparse
from pathlib import Path

from dafny_agents._benchmark_cli import (
    add_fuzzing_options, fuzzing_label, fuzzing_options, has_run_errors, print_fuzzing_summary,
)
from dafny_agents.fuzzing.benchmark_runner import fuzzing_report, run_fuzz_benchmarks, write_report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    add_fuzzing_options(parser)
    args = parser.parse_args(argv)
    root = Path(__file__).resolve().parents[1]
    try:
        config, replay, _ = fuzzing_options(args)
        run = run_fuzz_benchmarks(root, benchmark_id=args.benchmark, config=config, replay=replay)
        report = fuzzing_report(run)
        if args.json_output is not None:
            write_report(report, args.json_output)
    except (KeyError, OSError, TypeError, ValueError) as exc:
        parser.error(str(exc))

    for row in report["results"]:
        print(f"{row['implementation']}: {fuzzing_label(row)}")
    summary = report["summary"]
    print(f"\nVariants: {summary['total_variants']}")
    print_fuzzing_summary(summary)
    return int(has_run_errors(summary))


if __name__ == "__main__":
    raise SystemExit(main())
