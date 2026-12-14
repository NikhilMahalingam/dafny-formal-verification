"""Stop on the first counterexample. Compilation and worker errors are separate outcomes."""

from dataclasses import dataclass
from pathlib import Path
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


@dataclass
class Tests:
    status: str
    count: int
    detail: str = ""


def fuzz(path: Path, benchmark: str, count: int, seed: int) -> Tests:
    method, accepts = BENCHMARKS[benchmark]
    batch = generate_inputs(benchmark, random_count=count, seed=seed)
    with TemporaryDirectory() as folder:
        build = compile_file(path, folder)
        if build.status == CompilationStatus.COMPILATION_FAILED:
            return Tests("compile_failure", 0, "Dafny could not compile this method to Python.")
        if build.status != CompilationStatus.COMPILED:
            return Tests("error", 0, f"Build: {build.status}")
        for i, args in enumerate(batch.edge_cases + batch.random_cases, 1):
            result = execute_program(build, method, args, timeout=5)
            if result.status in {ExecutionStatus.RUNTIME_ERROR, ExecutionStatus.TIMEOUT}:
                return Tests("runtime_failure", i, f"Input {args!r} caused {result.status}.")
            if result.status != ExecutionStatus.EXECUTED:
                return Tests("error", i, f"Execution: {result.status}")
            if not accepts(*args, result.returned_value):
                return Tests("counterexample", i, f"Input {args!r} returned {result.returned_value}. "
                                         f"Expected {ORACLE_RULES[benchmark]}.")
    return Tests("passed", len(batch.edge_cases) + len(batch.random_cases))
