"""Shared command-line options for benchmark reports."""

import argparse
from dataclasses import fields
from pathlib import Path

from .fuzzing.benchmark_runner import FuzzingConfig, load_replay
from .fuzzing.input_generator import GeneratedInputs


def add_fuzzing_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--benchmark", metavar="ID", help="run only the selected benchmark")
    parser.add_argument("--random-count", type=int, help="random cases per benchmark (default: 100)")
    parser.add_argument("--seed", type=int, help="random seed (default: 42)")
    parser.add_argument("--edge-cases", action=argparse.BooleanOptionalAction, help="use edge cases (default: yes)")
    parser.add_argument("--compilation-timeout", type=float, help="build timeout in seconds (default: 60)")
    parser.add_argument("--execution-timeout", type=float, help="per-case timeout in seconds (default: 60)")
    parser.add_argument("--json-output", type=Path, metavar="PATH", help="write a new JSON report")
    parser.add_argument("--replay-inputs", type=Path, metavar="REPORT", help="reuse inputs from a JSON report")


def fuzzing_options(args: argparse.Namespace) -> tuple[FuzzingConfig, dict[str, GeneratedInputs] | None, dict]:
    if args.json_output is not None and args.json_output.exists():
        raise FileExistsError(f"Report output already exists: {args.json_output}")
    replay, recorded = None, {}
    if args.replay_inputs is not None:
        if any(value is not None for value in (args.random_count, args.seed, args.edge_cases)):
            raise ValueError("Replay uses the recorded inputs and generation settings")
        replay, recorded = load_replay(args.replay_inputs)

    overrides = vars(args) | {"include_edge_cases": args.edge_cases}
    settings = {field.name: recorded[field.name] for field in fields(FuzzingConfig) if field.name in recorded}
    settings.update({
        field.name: overrides[field.name] for field in fields(FuzzingConfig)
        if overrides.get(field.name) is not None
    })
    return FuzzingConfig(**settings), replay, recorded


def print_fuzzing_summary(summary: dict) -> None:
    print(f"Fuzzing passed: {summary['fuzzing_passed']}")
    print(f"Variants with incorrect outputs: {summary['behavioral_failures']}")
    print(f"Fuzzing unavailable: {summary['fuzzing_not_evaluated']}")
    print(f"Compilation errors: {summary['compilation_errors']}; execution errors: {summary['execution_errors']}")
    print(f"Tool errors: {summary['tool_errors']}; input, adapter, or oracle errors: {summary['evaluation_errors']}")
    print(f"Timeouts: {summary['timeouts']}")
    print(f"Total fuzzing runtime: {summary['total_fuzzing_seconds']:.3f}s")


def fuzzing_label(row: dict) -> str:
    outcome = row["fuzzing"]
    if outcome is None:
        return f"NOT_EVALUATED ({row['unavailable_reason']})"
    return (
        f"{row['fuzzing_status']} ({outcome['passed_tests']}/{outcome['planned_tests']} passed, "
        f"{outcome['incorrect_outputs']} incorrect, {outcome['elapsed_seconds']:.3f}s)"
    )


def has_run_errors(summary: dict) -> bool:
    return any(summary.get(key, 0) for key in (
        "compilation_errors", "execution_errors", "tool_errors", "evaluation_errors", "timeouts",
        "verification_input_errors", "verification_unknown",
    ))
