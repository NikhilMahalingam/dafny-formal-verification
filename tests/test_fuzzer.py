from pathlib import Path
from unittest.mock import Mock

import pytest

from dafny_agents.fuzzing import (
    CompilationResult,
    CompilationStatus,
    ExecutionResult,
    ExecutionStatus,
    FailureCategory,
    FuzzingStatus,
    fuzz_program,
    fuzzer,
    generate_inputs,
)


SOURCE = Path("example.dfy")


def _returned(value):
    return ExecutionResult(
        exit_code=0, elapsed_seconds=0.1, status=ExecutionStatus.EXECUTED, returned_value=value,
    )


@pytest.fixture
def interfaces(monkeypatch):
    def build(path, output_directory, *, timeout):
        artifact = Path(output_directory) / "program.py"
        artifact.write_text("# compiled artifact\n", encoding="utf-8")
        return CompilationResult(
            exit_code=0, elapsed_seconds=0.3, status=CompilationStatus.COMPILED,
            output_directory=artifact.parent, generated_files=(artifact,),
        )

    def execute(compiled, method, arguments, *, timeout):
        assert compiled.generated_files[0].is_file()
        assert method == "MaxInteger"
        return _returned(max(arguments))

    compile_mock = Mock(side_effect=build)
    execute_mock = Mock(side_effect=execute)
    monkeypatch.setattr(fuzzer, "compile_file", compile_mock)
    monkeypatch.setattr(fuzzer, "execute_program", execute_mock)
    return compile_mock, execute_mock


def test_generated_inputs_are_reproducible_and_compiled_once(interfaces):
    compile_mock, execute_mock = interfaces
    options = dict(random_count=4, seed=12, include_edge_cases=True)
    batch = generate_inputs("max_integer", **options)
    expected = batch.edge_cases + batch.random_cases

    for _ in range(2):
        result = fuzz_program(
            SOURCE, "max_integer", compilation_timeout=8, execution_timeout=2, **options,
        )

        assert result.status is FuzzingStatus.PASSED
        assert result.input_config == batch.config
        assert result.planned_tests == result.attempted_tests == result.passed_tests == len(expected)
        assert result.invalid_or_unevaluated_tests == 0
        assert result.unexecuted_tests == 0 and result.failures == ()
        assert tuple(call.args[2] for call in execute_mock.call_args_list) == expected
        assert all(call.kwargs == {"timeout": 2} for call in execute_mock.call_args_list)
        compile_mock.assert_called_once()
        assert compile_mock.call_args.args[0] == SOURCE
        assert compile_mock.call_args.kwargs == {"timeout": 8}
        assert not result.compilation.output_directory.exists()
        compile_mock.reset_mock()
        execute_mock.reset_mock()


def test_predefined_inputs_are_reused_and_mutations_do_not_affect_oracle(interfaces, monkeypatch):
    _, execute_mock = interfaces
    monkeypatch.setattr(fuzzer, "generate_inputs", Mock(side_effect=AssertionError("generation used")))

    def execute(compiled, method, arguments, *, timeout):
        assert method == "ArrayMax"
        (values,) = arguments
        values[-1] = 3
        return _returned(3)

    execute_mock.side_effect = execute
    inputs = [([1, 3, 10],)]
    for _ in range(2):
        result = fuzz_program(SOURCE, "array_max", test_inputs=iter(inputs))
        assert result.status is FuzzingStatus.INCORRECT_OUTPUT
        assert result.input_config is None and result.attempted_tests == 1
        (failure,) = result.failures
        assert failure.arguments == inputs[0] == ([1, 3, 10],)
        assert failure.expected == 10 and failure.actual == 3
        assert failure.elapsed_seconds == 0.1
        assert not result.compilation.output_directory.exists()


def test_compile_failure_skips_execution_and_cleans_up(interfaces):
    compile_mock, execute_mock = interfaces

    def fail(path, output_directory, *, timeout):
        Path(output_directory, "partial.py").touch()
        return CompilationResult(
            exit_code=2, elapsed_seconds=0.4, status=CompilationStatus.COMPILATION_FAILED,
            stdout="Dafny parser error",
        )

    compile_mock.side_effect = fail
    result = fuzz_program(SOURCE, "max_integer", test_inputs=[(5, 3), (6, 4)])
    assert result.status is FuzzingStatus.COMPILATION_FAILED
    assert result.compilation.stdout == "Dafny parser error"
    assert result.planned_tests == result.unexecuted_tests == result.invalid_or_unevaluated_tests == 2
    assert result.attempted_tests == result.passed_tests == 0
    execute_mock.assert_not_called()
    assert not Path(compile_mock.call_args.args[1]).exists()


@pytest.mark.parametrize(
    ("benchmark", "arguments"),
    [
        ("max_integer", (True, 3)),
        ("max_integer", (1,)),
        ("array_max", ([],)),
        ("array_max", (["2"],)),
        ("linear_search", ([], False)),
        ("linear_search", None),
    ],
)
def test_invalid_cases_never_reach_executor(interfaces, benchmark, arguments):
    _, execute_mock = interfaces
    result = fuzz_program(SOURCE, benchmark, test_inputs=[arguments])
    assert result.status is FuzzingStatus.EVALUATION_ERROR
    assert result.attempted_tests == result.incorrect_outputs == 0
    assert result.planned_tests == result.unexecuted_tests == result.invalid_or_unevaluated_tests == 1
    assert result.failures[0].arguments == arguments
    assert result.failures[0].category is FailureCategory.INVALID_INPUT
    assert result.failures[0].error
    execute_mock.assert_not_called()


@pytest.mark.parametrize("index", [0, 2])
def test_any_matching_index_passes(interfaces, index):
    _, execute_mock = interfaces
    execute_mock.side_effect = None
    execute_mock.return_value = _returned(index)
    result = fuzz_program(SOURCE, "linear_search", test_inputs=[([4, 2, 4], 4)])
    assert result.status is FuzzingStatus.PASSED and result.passed_tests == 1


@pytest.mark.parametrize(
    ("execution_status", "overall", "category"),
    [
        (ExecutionStatus.RUNTIME_ERROR, FuzzingStatus.RUNTIME_ERROR, FailureCategory.RUNTIME_ERROR),
        (ExecutionStatus.TIMEOUT, FuzzingStatus.TIMEOUT, FailureCategory.TIMEOUT),
        (ExecutionStatus.ADAPTER_ERROR, FuzzingStatus.EVALUATION_ERROR, FailureCategory.ADAPTER_ERROR),
        (ExecutionStatus.TOOL_ERROR, FuzzingStatus.EVALUATION_ERROR, FailureCategory.ADAPTER_ERROR),
    ],
)
def test_execution_failures_preserve_diagnostics(interfaces, execution_status, overall, category):
    _, execute_mock = interfaces
    execution = ExecutionResult(
        exit_code=None, elapsed_seconds=0.5, status=execution_status, stderr="details",
        error="execution diagnostic", timed_out=execution_status is ExecutionStatus.TIMEOUT,
    )
    execute_mock.side_effect = [execution]
    result = fuzz_program(SOURCE, "max_integer", test_inputs=[(1, 2)])
    assert result.status is overall
    (failure,) = result.failures
    assert failure.category is category
    assert failure.execution is execution and failure.elapsed_seconds == 0.5
    assert failure.actual is None and failure.expected == 2
    assert result.attempted_tests == 1 and result.passed_tests == result.incorrect_outputs == 0


def test_oracle_error_is_not_an_incorrect_output(interfaces, monkeypatch):
    def oracle(first, second, result):
        if first == 2:
            raise RuntimeError("oracle failed")
        return True

    monkeypatch.setitem(fuzzer._BENCHMARKS, "max_integer", ("MaxInteger", oracle))
    result = fuzz_program(SOURCE, "max_integer", test_inputs=[(1, 2), (2, 3)])
    assert result.status is FuzzingStatus.EVALUATION_ERROR
    assert result.attempted_tests == 2 and result.passed_tests == 1
    assert result.incorrect_outputs == 0 and result.invalid_or_unevaluated_tests == 1
    (failure,) = result.failures
    assert failure.category is FailureCategory.ORACLE_ERROR
    assert failure.actual == 3 and failure.error == "RuntimeError: oracle failed"


def test_mixed_outcomes_are_counted_separately(interfaces):
    _, execute_mock = interfaces
    execute_mock.side_effect = [
        _returned(2),
        _returned(1),
        ExecutionResult(exit_code=3, elapsed_seconds=0.1, status=ExecutionStatus.RUNTIME_ERROR),
        ExecutionResult(
            exit_code=None, elapsed_seconds=0.5, status=ExecutionStatus.TIMEOUT, timed_out=True,
        ),
        ExecutionResult(exit_code=2, elapsed_seconds=0.1, status=ExecutionStatus.ADAPTER_ERROR),
    ]
    result = fuzz_program(SOURCE, "max_integer", test_inputs=[(1, 2)] * 5 + [(False, 2)])
    assert result.status is FuzzingStatus.INCORRECT_OUTPUT
    assert result.planned_tests == 6 and result.attempted_tests == 5 and result.passed_tests == 1
    assert result.incorrect_outputs == result.runtime_errors == result.timeouts == 1
    assert result.invalid_or_unevaluated_tests == 2 and result.unexecuted_tests == 1
    assert [failure.case_index for failure in result.failures] == [1, 2, 3, 4, 5]


def test_early_stop_skips_cases_after_first_behavioral_failure(interfaces):
    _, execute_mock = interfaces
    execute_mock.side_effect = [_returned(2), _returned(1)]
    result = fuzz_program(
        SOURCE, "max_integer", test_inputs=[(True, 3), (1, 2), (1, 2), (1, 2), (1, 2)],
        stop_on_first_failure=True,
    )
    assert result.status is FuzzingStatus.INCORRECT_OUTPUT
    assert result.planned_tests == 5 and result.attempted_tests == 2 and result.passed_tests == 1
    assert result.unexecuted_tests == result.invalid_or_unevaluated_tests == 3
    assert [failure.case_index for failure in result.failures] == [0, 2]
    assert execute_mock.call_count == 2


@pytest.mark.parametrize(
    "options", [{"test_inputs": []}, {"random_count": 0, "include_edge_cases": False}],
)
def test_empty_run_cannot_pass(interfaces, options):
    compile_mock, execute_mock = interfaces
    result = fuzz_program(SOURCE, "max_integer", **options)
    assert result.status is FuzzingStatus.EVALUATION_ERROR
    assert result.planned_tests == result.attempted_tests == 0
    assert result.error == "No test cases were supplied or generated"
    compile_mock.assert_not_called()
    execute_mock.assert_not_called()


@pytest.mark.parametrize("options", [{"compilation_timeout": -1}, {"execution_timeout": 0}])
def test_invalid_timeouts_are_evaluation_errors(interfaces, options):
    compile_mock, execute_mock = interfaces
    result = fuzz_program(SOURCE, "max_integer", test_inputs=[(1, 2)], **options)
    assert result.status is FuzzingStatus.EVALUATION_ERROR
    assert "positive number of seconds" in result.error
    compile_mock.assert_not_called()
    execute_mock.assert_not_called()
