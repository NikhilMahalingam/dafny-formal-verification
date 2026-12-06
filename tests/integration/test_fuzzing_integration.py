import shutil
import tempfile
from pathlib import Path

import pytest

from dafny_agents.fuzzing import CompilationStatus, FuzzingStatus, fuzz_program, generate_inputs


pytestmark = [
    pytest.mark.dafny_integration,
    pytest.mark.skipif(shutil.which("dafny") is None, reason="Dafny is not on PATH"),
]
BENCHMARKS = Path(__file__).resolve().parents[2] / "benchmarks"


@pytest.fixture(scope="module")
def inputs_by_benchmark():
    return {
        benchmark: generate_inputs(benchmark, random_count=12, seed=42)
        for benchmark in ("max_integer", "array_max", "linear_search")
    }


@pytest.mark.parametrize(
    ("benchmark", "variant", "expected_status"),
    [
        ("max_integer", "verified", FuzzingStatus.PASSED),
        ("max_integer", "buggy", FuzzingStatus.INCORRECT_OUTPUT),
        ("array_max", "verified", FuzzingStatus.PASSED),
        ("array_max", "buggy", FuzzingStatus.INCORRECT_OUTPUT),
        ("array_max", "incomplete", FuzzingStatus.PASSED),
        ("linear_search", "verified", FuzzingStatus.PASSED),
        ("linear_search", "buggy", FuzzingStatus.INCORRECT_OUTPUT),
        ("linear_search", "incomplete", FuzzingStatus.PASSED),
    ],
)
def test_fuzz_benchmark_variants(inputs_by_benchmark, benchmark, variant, expected_status):
    batch = inputs_by_benchmark[benchmark]
    cases = batch.edge_cases + batch.random_cases
    result = fuzz_program(BENCHMARKS / benchmark / f"{variant}.dfy", benchmark, test_inputs=cases)

    assert result.status is expected_status, result
    assert result.compilation.status is CompilationStatus.COMPILED
    assert result.planned_tests == result.attempted_tests == len(cases)
    assert result.passed_tests + result.incorrect_outputs == len(cases)
    assert not result.compilation.output_directory.exists()

    print(f"{benchmark}/{variant}: {result.passed_tests}/{len(cases)} passed, "
          f"{result.incorrect_outputs} incorrect ({result.elapsed_seconds:.3f}s)")
    for failure in result.failures:
        origin = "edge" if failure.case_index < len(batch.edge_cases) else "random"
        print(f"  {origin} #{failure.case_index}: {failure.arguments!r} -> {failure.actual!r}, "
              f"expected {failure.expected}")


@pytest.mark.parametrize(
    ("benchmark", "arguments", "actual", "expected"),
    [
        ("max_integer", (5, 3), 3, 5),
        ("array_max", ([1, 3, 10],), 3, 10),
        ("linear_search", ([2, 4, 6], 6), -1, "an in-bounds index containing the target"),
    ],
)
def test_replay_documented_counterexamples(benchmark, arguments, actual, expected):
    result = fuzz_program(BENCHMARKS / benchmark / "buggy.dfy", benchmark, test_inputs=[arguments])
    assert result.status is FuzzingStatus.INCORRECT_OUTPUT, result
    (failure,) = result.failures
    assert failure.arguments == arguments and failure.actual == actual and failure.expected == expected
    print(f"{benchmark} replay: {failure.arguments!r} -> {failure.actual!r}, expected {failure.expected}")


def test_fuzz_generated_cases_cleans_compiler_and_worker_artifacts(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    result = fuzz_program(
        BENCHMARKS / "linear_search" / "verified.dfy", "linear_search",
        random_count=2, seed=7, include_edge_cases=False,
    )
    assert result.status is FuzzingStatus.PASSED, result
    assert result.planned_tests == result.passed_tests == 2
    assert result.input_config.seed == 7
    assert list(tmp_path.iterdir()) == []
