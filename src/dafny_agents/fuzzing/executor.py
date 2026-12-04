"""Execute trusted, locally compiled Dafny benchmarks in a subprocess."""

import json
import os
import sys
from dataclasses import asdict, dataclass, replace
from enum import StrEnum
from os import PathLike
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from .._dafny_process import ProcessResult, check_timeout, run_process
from .compiler import CompilationResult, CompilationStatus


class ExecutionStatus(StrEnum):
    EXECUTED = "EXECUTED"
    ADAPTER_ERROR = "ADAPTER_ERROR"
    RUNTIME_ERROR = "RUNTIME_ERROR"
    TIMEOUT = "TIMEOUT"
    TOOL_ERROR = "TOOL_ERROR"


@dataclass(frozen=True, kw_only=True)
class ExecutionResult(ProcessResult):
    """Returned integer and raw diagnostics from one execution attempt."""

    status: ExecutionStatus
    returned_value: int | None = None


_ARTIFACTS = ("module_.py", "_dafny/__init__.py", "System_/__init__.py")
_WORKER_STATUSES = {
    0: ExecutionStatus.EXECUTED,
    2: ExecutionStatus.ADAPTER_ERROR,
    3: ExecutionStatus.RUNTIME_ERROR,
}


def _artifact_directory(compiled: CompilationResult | str | PathLike[str]) -> Path:
    if isinstance(compiled, CompilationResult):
        if compiled.status is not CompilationStatus.COMPILED or compiled.output_directory is None:
            raise ValueError("Execution requires a successful compilation result")
        compiled = compiled.output_directory
    directory = Path(compiled).absolute()
    for artifact in _ARTIFACTS:
        if not (directory / artifact).is_file():
            raise ValueError(f"Missing compilation artifact: {directory / artifact}")
    return directory


def _read_response(process: ProcessResult, response: Path) -> ExecutionResult:
    if process.timed_out:
        return ExecutionResult(**asdict(process), status=ExecutionStatus.TIMEOUT)
    if process.error is not None:
        return ExecutionResult(**asdict(process), status=ExecutionStatus.TOOL_ERROR)

    try:
        payload = json.loads(response.read_text(encoding="utf-8"))
        status = _WORKER_STATUSES.get(process.exit_code)
        if not isinstance(payload, dict) or status is None or payload.get("status") != status:
            raise ValueError("Worker response does not agree with its exit code")
        if status is ExecutionStatus.EXECUTED:
            value = payload.get("value")
            if type(value) is not int:
                raise ValueError("Worker response is missing an integer return value")
            return ExecutionResult(**asdict(process), status=status, returned_value=value)
        error = payload.get("error")
        if not isinstance(error, str) or not error:
            raise ValueError("Worker error response is missing a message")
        return ExecutionResult(**asdict(replace(process, error=error)), status=status)
    except (OSError, ValueError, RecursionError) as exc:
        process = replace(process, error=f"Invalid execution response: {exc}")
        return ExecutionResult(**asdict(process), status=ExecutionStatus.TOOL_ERROR)


def execute_program(
    compiled: CompilationResult | str | PathLike[str],
    method: str,
    arguments: list[object] | tuple[object, ...],
    *,
    timeout: float = 60,
) -> ExecutionResult:
    """Execute one call using trusted benchmark artifacts and a fresh interpreter."""
    started = perf_counter()
    try:
        check_timeout(timeout)
        artifacts = _artifact_directory(compiled)
    except (OSError, TypeError, ValueError) as exc:
        return ExecutionResult(
            None, perf_counter() - started, status=ExecutionStatus.TOOL_ERROR, error=str(exc),
        )

    try:
        if not isinstance(method, str) or not method.isidentifier():
            raise ValueError("Expected a valid method name")
        if not isinstance(arguments, (list, tuple)):
            raise ValueError("Expected a list or tuple of arguments")
        payload = json.dumps({"method": method, "arguments": arguments}, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as exc:
        return ExecutionResult(
            None, perf_counter() - started, status=ExecutionStatus.ADAPTER_ERROR, error=str(exc),
        )

    try:
        with TemporaryDirectory(prefix="dafny-execution-", ignore_cleanup_errors=True) as directory:
            workspace = Path(directory)
            request = workspace / "request.json"
            response = workspace / "response.json"
            request.write_text(payload, encoding="utf-8")
            worker = Path(__file__).absolute().with_name("_execution_worker.py")
            # Start CPython directly on Windows so job assignment can contain its children.
            python = getattr(sys, "_base_executable", None) if os.name == "nt" else sys.executable
            command = [
                python or sys.executable, "-I", "-B", "-u", str(worker),
                str(artifacts), str(request), str(response),
            ]
            process = run_process(command, timeout=timeout, tool_name="Python", cwd=workspace)
            return _read_response(process, response)
    except OSError as exc:
        return ExecutionResult(
            None, perf_counter() - started, status=ExecutionStatus.TOOL_ERROR,
            error=f"Could not prepare the execution workspace: {exc}",
        )
