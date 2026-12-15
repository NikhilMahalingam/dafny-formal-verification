"""Stop on the first counterexample. Compilation and worker errors are separate outcomes."""

from bisect import bisect_left
from dataclasses import dataclass
from math import isqrt
from pathlib import Path
from random import Random
from tempfile import TemporaryDirectory

from ..oracles import ORACLE_RULES, check_array_max, check_linear_search, check_max_integer
from .compiler import CompilationStatus, compile_file
from .executor import ExecutionStatus, execute_program
from .input_generator import generate_inputs


BENCHMARKS = {
    "max_integer": ("MaxInteger", check_max_integer),
    "array_max": ("ArrayMax", check_array_max),
    "linear_search": ("LinearSearch", check_linear_search),
}


#DafnyBench methods whose preconditions and return types have explicit adapters.
DAFNYBENCH_ORACLES = {
    "Clover_cal_sum": ("Sum", lambda n: n * (n + 1) // 2),
    "Clover_integer_square_root": ("SquareRoot", isqrt),
    "Clover_min_array": ("minArray", min),
    "Clover_max_array": ("maxArray", max),
    "Clover_binary_search": ("BinarySearch", bisect_left),
    "Clover_find": ("Find", lambda a, key: a.index(key) if key in a else -1),
}


def inputs(name, count, seed):
    if name in {"Clover_cal_sum", "Clover_integer_square_root"}:
        rng = Random(seed)
        values = [0, 1, 2, 3, 4, 9, 10, 100]
        values.extend(rng.randrange(500) for _ in range(count))
        return [(n,) for n in values]
    kind = name
    if name in DAFNYBENCH_ORACLES:
        kind = "array_max" if name in {"Clover_min_array", "Clover_max_array"} else "linear_search"
    batch = generate_inputs(kind, random_count=count, seed=seed)
    cases = batch.edge_cases + batch.random_cases
    if name == "Clover_binary_search":
        return [(sorted(a), key) for a, key in cases]
    return cases


@dataclass
class Tests:
    status: str
    count: int
    detail: str = ""


def fuzz(path: Path, benchmark: str, count: int, seed: int) -> Tests:
    methods = DAFNYBENCH_ORACLES if benchmark in DAFNYBENCH_ORACLES else BENCHMARKS
    method, oracle = methods[benchmark]
    cases = inputs(benchmark, count, seed)
    with TemporaryDirectory() as folder:
        build = compile_file(path, folder)
        if build.status == CompilationStatus.COMPILATION_FAILED:
            return Tests("compile_failure", 0, "Dafny could not compile this method to Python.")
        if build.status != CompilationStatus.COMPILED:
            return Tests("error", 0, f"Build: {build.status}")
        for i, args in enumerate(cases, 1):
            result = execute_program(build, method, args, timeout=5)
            if result.status in {ExecutionStatus.RUNTIME_ERROR, ExecutionStatus.TIMEOUT}:
                return Tests("runtime_failure", i, f"Input {args!r} caused {result.status}.")
            if result.status != ExecutionStatus.EXECUTED:
                return Tests("error", i, f"Execution: {result.status}")
            if benchmark in DAFNYBENCH_ORACLES:
                expected = oracle(*args)
                correct = result.returned_value == expected
            else:
                expected = ORACLE_RULES[benchmark]
                correct = oracle(*args, result.returned_value)
            if not correct:
                return Tests("counterexample", i, f"Input {args!r} returned {result.returned_value}. Expected {expected}.")
    return Tests("passed", len(cases))
