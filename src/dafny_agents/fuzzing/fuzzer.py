"""Use correctness oracles to fuzz trusted local Dafny benchmarks."""

from collections import Counter
from collections.abc import Iterable
from copy import deepcopy
from dataclasses import dataclass
from enum import StrEnum
from os import PathLike
from tempfile import TemporaryDirectory
from time import perf_counter

from .._dafny_process import check_timeout
from ..oracles import (
    _expected_array_max,
    _expected_max_integer,
    _validate_search_inputs,
    check_array_max,
    check_linear_search,
    check_max_integer,
)
from .compiler import CompilationResult, CompilationStatus, compile_file
from .executor import ExecutionResult, ExecutionStatus, execute_program
from .input_generator import Arguments, InputConfig, generate_inputs


class FuzzingStatus(StrEnum):
    PASSED = "PASSED"
    INCORRECT_OUTPUT = "INCORRECT_OUTPUT"
    RUNTIME_ERROR = "RUNTIME_ERROR"
    TIMEOUT = "TIMEOUT"
    COMPILATION_FAILED = "COMPILATION_FAILED"
    EVALUATION_ERROR = "EVALUATION_ERROR"


class FailureCategory(StrEnum):
    INCORRECT_OUTPUT = "INCORRECT_OUTPUT"
    RUNTIME_ERROR = "RUNTIME_ERROR"
    TIMEOUT = "TIMEOUT"
    INVALID_INPUT = "INVALID_INPUT"
    ADAPTER_ERROR = "ADAPTER_ERROR"
    ORACLE_ERROR = "ORACLE_ERROR"


@dataclass(frozen=True, kw_only=True)
class FuzzFailure:
    case_index: int
    arguments: object
    category: FailureCategory
    expected: int | str | None = None
    execution: ExecutionResult | None = None
    error: str | None = None

    @property
    def actual(self) -> int | None:
        return self.execution.returned_value if self.execution else None

    @property
    def elapsed_seconds(self) -> float:
        return self.execution.elapsed_seconds if self.execution else 0.0


@dataclass(frozen=True, kw_only=True)
class FuzzingResult:
    benchmark_id: str
    status: FuzzingStatus
    elapsed_seconds: float
    compilation: CompilationResult | None = None
    input_config: InputConfig | None = None
    planned_tests: int = 0
    attempted_tests: int = 0
    passed_tests: int = 0
    incorrect_outputs: int = 0
    runtime_errors: int = 0
    timeouts: int = 0
    invalid_or_unevaluated_tests: int = 0
    unexecuted_tests: int = 0
    failures: tuple[FuzzFailure, ...] = ()
    error: str | None = None


_BENCHMARKS = {
    "max_integer": ("MaxInteger", check_max_integer),
    "array_max": ("ArrayMax", check_array_max),
    "linear_search": ("LinearSearch", check_linear_search),
}


_EXECUTION_FAILURES = {
    ExecutionStatus.RUNTIME_ERROR: FailureCategory.RUNTIME_ERROR,
    ExecutionStatus.TIMEOUT: FailureCategory.TIMEOUT,
    ExecutionStatus.ADAPTER_ERROR: FailureCategory.ADAPTER_ERROR,
    ExecutionStatus.TOOL_ERROR: FailureCategory.ADAPTER_ERROR,
}

_BEHAVIORAL_FAILURES = {
    FailureCategory.INCORRECT_OUTPUT: FuzzingStatus.INCORRECT_OUTPUT,
    FailureCategory.RUNTIME_ERROR: FuzzingStatus.RUNTIME_ERROR,
    FailureCategory.TIMEOUT: FuzzingStatus.TIMEOUT,
}


def supports_fuzzing(benchmark_id: str) -> bool:
    """Return whether this benchmark has an execution adapter and oracle."""
    return benchmark_id in _BENCHMARKS


def _prepare_case(benchmark_id: str, case: object) -> tuple[Arguments, int | str]:
    if not isinstance(case, (list, tuple)):
        raise TypeError("Each test case must be a list or tuple of arguments")
    if benchmark_id == "max_integer":
        expected = _expected_max_integer(*case)
        return tuple(case), expected
    if benchmark_id == "array_max":
        expected = _expected_array_max(*case)
        return (list(case[0]),), expected

    values, target = case
    _validate_search_inputs(values, target)
    expected = "an in-bounds index containing the target" if target in values else -1
    return (list(values), target), expected


def _test_case(
    compilation: CompilationResult, benchmark_id: str, case_index: int, case: object, timeout: float,
) -> FuzzFailure | None:
    try:
        arguments, expected = _prepare_case(benchmark_id, case)
    except (TypeError, ValueError) as exc:
        return FuzzFailure(
            case_index=case_index, arguments=case, category=FailureCategory.INVALID_INPUT,
            error=str(exc),
        )

    method, oracle = _BENCHMARKS[benchmark_id]
    execution = execute_program(compilation, method, deepcopy(arguments), timeout=timeout)
    if execution.status is not ExecutionStatus.EXECUTED:
        return FuzzFailure(
            case_index=case_index, arguments=arguments, expected=expected, execution=execution,
            category=_EXECUTION_FAILURES[execution.status],
        )

    try:
        accepted = oracle(*arguments, execution.returned_value)
        if type(accepted) is not bool:
            raise TypeError("The correctness oracle must return a boolean")
    except Exception as exc:
        return FuzzFailure(
            case_index=case_index, arguments=arguments, expected=expected, execution=execution,
            category=FailureCategory.ORACLE_ERROR, error=f"{type(exc).__name__}: {exc}",
        )
    if accepted:
        return None
    return FuzzFailure(
        case_index=case_index, arguments=arguments, expected=expected, execution=execution,
        category=FailureCategory.INCORRECT_OUTPUT,
    )


def _overall_status(
    compilation: CompilationResult | None, counts: Counter[FailureCategory], all_passed: bool,
) -> FuzzingStatus:
    if compilation is not None and compilation.status is not CompilationStatus.COMPILED:
        return FuzzingStatus.COMPILATION_FAILED
    for category, status in _BEHAVIORAL_FAILURES.items():
        if counts[category]:
            return status
    return FuzzingStatus.PASSED if all_passed else FuzzingStatus.EVALUATION_ERROR


def fuzz_program(
    path: str | PathLike[str],
    benchmark_id: str,
    *,
    random_count: int = 100,
    seed: int = 42,
    compilation_timeout: float = 60,
    execution_timeout: float = 60,
    include_edge_cases: bool = True,
    stop_on_first_failure: bool = False,
    test_inputs: Iterable[object] | None = None,
) -> FuzzingResult:
    """Compile once and check each case against the benchmark's oracle.

    Use trusted local sources. Supplied test inputs replace generation entirely.
    Early stopping applies to incorrect outputs, runtime errors, and timeouts.
    """
    started = perf_counter()
    config = None
    try:
        if not supports_fuzzing(benchmark_id):
            raise ValueError(f"Unsupported benchmark identifier: {benchmark_id!r}")
        check_timeout(compilation_timeout)
        check_timeout(execution_timeout)
        if type(stop_on_first_failure) is not bool:
            raise TypeError("stop_on_first_failure must be a boolean")
        if test_inputs is None:
            generated = generate_inputs(
                benchmark_id, random_count=random_count, seed=seed, include_edge_cases=include_edge_cases,
            )
            config = generated.config
            cases = generated.edge_cases + generated.random_cases
        else:
            cases = tuple(deepcopy(case) for case in test_inputs)
    except Exception as exc:
        return FuzzingResult(
            benchmark_id=benchmark_id, status=FuzzingStatus.EVALUATION_ERROR,
            elapsed_seconds=perf_counter() - started, error=f"{type(exc).__name__}: {exc}",
        )

    compilation = None
    failures: list[FuzzFailure] = []
    passed = 0
    error = None
    if cases:
        try:
            with TemporaryDirectory(prefix="dafny-fuzz-") as directory:
                compilation = compile_file(path, directory, timeout=compilation_timeout)
                if compilation.status is CompilationStatus.COMPILED:
                    for index, case in enumerate(cases):
                        failure = _test_case(compilation, benchmark_id, index, case, execution_timeout)
                        if failure is None:
                            passed += 1
                            continue
                        failures.append(failure)
                        if stop_on_first_failure and failure.category in _BEHAVIORAL_FAILURES:
                            break
        except OSError as exc:
            error = f"Fuzzing could not use its temporary workspace: {exc}"
    else:
        error = "No test cases were supplied or generated"

    counts = Counter(failure.category for failure in failures)
    attempted = passed + sum(failure.execution is not None for failure in failures)
    incorrect = counts[FailureCategory.INCORRECT_OUTPUT]
    runtime_errors = counts[FailureCategory.RUNTIME_ERROR]
    timeouts = counts[FailureCategory.TIMEOUT]
    return FuzzingResult(
        benchmark_id=benchmark_id,
        status=_overall_status(compilation, counts, error is None and passed == len(cases)),
        elapsed_seconds=perf_counter() - started,
        compilation=compilation,
        input_config=config,
        planned_tests=len(cases),
        attempted_tests=attempted,
        passed_tests=passed,
        incorrect_outputs=incorrect,
        runtime_errors=runtime_errors,
        timeouts=timeouts,
        invalid_or_unevaluated_tests=len(cases) - passed - incorrect - runtime_errors - timeouts,
        unexecuted_tests=len(cases) - attempted,
        failures=tuple(failures),
        error=error,
    )
