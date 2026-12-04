import shutil
from pathlib import Path

import pytest

from dafny_agents.fuzzing import CompilationStatus, ExecutionStatus, compile_file, execute_program
from dafny_agents.oracles import check_array_max, check_linear_search, check_max_integer


pytestmark = [
    pytest.mark.dafny_integration,
    pytest.mark.skipif(shutil.which("dafny") is None, reason="Dafny is not on PATH"),
]

ROOT = Path(__file__).resolve().parents[2]
CASES = {
    "max_integer": ("MaxInteger", check_max_integer, [(5, 3), (-5, -2), (4, 4)]),
    "array_max": ("ArrayMax", check_array_max, [([1, 3, 10],), ([-5, -2, -8],), ([7],), ([3, 3, 3],)]),
    "linear_search": ("LinearSearch", check_linear_search,
                      [([2, 4, 6], 6), ([2, 4, 6], 5), ([1, 2, 2, 3], 2), ([], 1)]),
}


@pytest.mark.parametrize(
    ("benchmark", "variant", "wrong_outputs"),
    [
        ("max_integer", "verified", {}),
        ("max_integer", "buggy", {0: 3, 1: -5}),
        ("array_max", "verified", {}),
        ("array_max", "buggy", {0: 3}),
        ("array_max", "incomplete", {}),
        ("linear_search", "verified", {}),
        ("linear_search", "buggy", {0: -1}),
        ("linear_search", "incomplete", {}),
    ],
)
def test_execute_benchmark(tmp_path, benchmark, variant, wrong_outputs):
    source = ROOT / "benchmarks" / benchmark / f"{variant}.dfy"
    compiled = compile_file(source, tmp_path / "Python output")
    assert compiled.status is CompilationStatus.COMPILED, compiled
    method, oracle, inputs = CASES[benchmark]
    outputs = []

    for index, arguments in enumerate(inputs):
        # Exercise both the result and the generated-directory entry points.
        target = compiled if index == 0 else compiled.output_directory
        outcome = execute_program(target, method, arguments)
        assert outcome.status is ExecutionStatus.EXECUTED, outcome
        assert outcome.exit_code == 0 and type(outcome.returned_value) is int
        assert oracle(*arguments, outcome.returned_value) is (index not in wrong_outputs)
        if index in wrong_outputs:
            assert outcome.returned_value == wrong_outputs[index]
        outputs.append(outcome.returned_value)

    print(f"{benchmark}/{variant}: {outputs}; incorrect input indices: {sorted(wrong_outputs)}")


def _compile_fixture(tmp_path, program):
    source = tmp_path / "test program.dfy"
    source.write_text(program, encoding="utf-8")
    compiled = compile_file(source, tmp_path / "Python output")
    assert compiled.status is CompilationStatus.COMPILED, compiled
    return compiled


def test_program_output_and_array_mutation_are_isolated(tmp_path):
    compiled = _compile_fixture(tmp_path, r'''
method LinearSearch(values: array<int>, target: int) returns (index: int)
  modifies values
{
  print "{\"status\":\"EXECUTED\",\"value\":999}\n";
  index := values[0];
  values[0] := target;
}
''')
    assert compiled.output_directory is not None
    original_files = {
        path: path.read_bytes()
        for path in compiled.output_directory.rglob("*")
        if path.is_file()
    }
    values = [-3, 2, 2]
    for _ in range(2):
        outcome = execute_program(compiled, "LinearSearch", [values, 9])
        assert outcome.status is ExecutionStatus.EXECUTED, outcome
        assert outcome.returned_value == -3
        assert outcome.stdout.strip() == '{"status":"EXECUTED","value":999}'
        assert values == [-3, 2, 2]

    missing = execute_program(compiled, "ArrayMax", [[1]])
    assert missing.status is ExecutionStatus.ADAPTER_ERROR, missing
    assert missing.error and "missing from the compiled program" in missing.error
    assert {
        path: path.read_bytes()
        for path in compiled.output_directory.rglob("*")
        if path.is_file()
    } == original_files


def test_real_runtime_exception_and_invalid_input_stay_distinct(tmp_path):
    compiled = _compile_fixture(tmp_path, """
method ArrayMax(values: array<int>) returns (result: int)
{
  result := values[values.Length];
}
""")
    error = execute_program(compiled, "ArrayMax", [[7]])
    invalid = execute_program(compiled, "ArrayMax", [[]])

    assert error.status is ExecutionStatus.RUNTIME_ERROR, error
    assert error.exit_code == 3 and error.error and "IndexError" in error.error
    assert "Traceback" in error.stderr
    assert invalid.status is ExecutionStatus.ADAPTER_ERROR, invalid
    assert invalid.exit_code == 2 and invalid.error and "nonempty" in invalid.error


def test_infinite_dafny_loop_is_stopped_by_execution_timeout(tmp_path):
    compiled = _compile_fixture(tmp_path, """
method MaxInteger(first: int, second: int) returns (result: int)
  decreases *
{
  result := first;
  while true
    decreases *
  {}
}
""")
    outcome = execute_program(compiled, "MaxInteger", (5, 3), timeout=0.5)

    assert outcome.status is ExecutionStatus.TIMEOUT and outcome.timed_out, outcome
    assert outcome.exit_code is None and outcome.returned_value is None
