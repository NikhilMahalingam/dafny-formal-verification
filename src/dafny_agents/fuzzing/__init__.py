"""Compile and execute trusted benchmarks for future fuzzing."""

from .compiler import CompilationResult, CompilationStatus, compile_file
from .executor import ExecutionResult, ExecutionStatus, execute_program

__all__ = [
    "CompilationResult", "CompilationStatus", "ExecutionResult", "ExecutionStatus",
    "compile_file", "execute_program",
]
