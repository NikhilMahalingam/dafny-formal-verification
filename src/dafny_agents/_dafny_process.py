"""Shared subprocess handling for Dafny builds, verification, and execution."""

from __future__ import annotations

import os
import signal
import subprocess
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from tempfile import TemporaryFile
from time import perf_counter
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ._windows_job import WindowsJob


@dataclass(frozen=True)
class ProcessResult:
    """Output from a subprocess, with no exit code if it could not complete."""

    exit_code: int | None
    elapsed_seconds: float
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False
    error: str | None = None


def _read_output(stream) -> str:
    stream.seek(0)
    return stream.read().decode("utf-8", errors="surrogateescape")


_CLEANUP_TIMEOUT = 3


def _attach_windows_job(pid: int) -> WindowsJob | None:
    from ._windows_job import WindowsJob

    try:
        return WindowsJob(pid)
    except OSError:
        #Restricted Windows environments can reject nested jobs.
        return None


def _stop_process_tree(
    process: subprocess.Popen[bytes], job: WindowsJob | None, tool_name: str = "Dafny"
) -> str | None:
    error = None
    if job is not None:
        try:
            job.terminate()
        except OSError:
            job = None  #Fall back to taskkill.

    try:
        if job is None and os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        elif job is None:
            if process.poll() is None:
                taskkill = Path(os.environ["SystemRoot"]) / "System32" / "taskkill.exe"
                result = subprocess.run(
                    [str(taskkill), "/PID", str(process.pid), "/T", "/F"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=_CLEANUP_TIMEOUT,
                )
                if result.returncode:
                    error = f"Could not stop {tool_name} children (taskkill exit {result.returncode})."
            else:
                error = f"{tool_name} exited before its children could be stopped."
    except ProcessLookupError:
        pass  #The process group already exited.
    except (KeyError, OSError, subprocess.TimeoutExpired) as exc:
        error = f"Could not stop {tool_name} children: {exc}"

    try:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=_CLEANUP_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"Could not stop or reap the {tool_name} process: {exc}"
    return error


def check_timeout(timeout: float) -> None:
    """Reject invalid subprocess timeout arguments."""
    try:
        if type(timeout) in (int, float) and isfinite(timeout) and timeout > 0:
            return
    except OverflowError:
        pass
    raise ValueError("The timeout must be a finite, positive number of seconds.")


def check_dafny_source(path: str | os.PathLike[str], timeout: float) -> Path:
    check_timeout(timeout)
    try:
        source = Path(path).absolute()
        if not source.is_file():
            raise FileNotFoundError(source)
        with source.open("rb"):
            return source
    except (OSError, TypeError, ValueError) as exc:
        raise ValueError(f"Could not read Dafny source file: {exc}") from exc


def _wait(process, timeout, tool_name):
    job = None
    try:
        if os.name == "nt":
            job = _attach_windows_job(process.pid)
        return process.wait(timeout=timeout), False, None
    except subprocess.TimeoutExpired:
        return None, True, _stop_process_tree(process, job, tool_name)
    except BaseException:
        _stop_process_tree(process, job, tool_name)
        raise
    finally:
        if job is not None:
            job.close()


def run_process(
    command: list[str], *, timeout: float, tool_name: str, cwd: Path | None = None
) -> ProcessResult:
    started = perf_counter()
    try:
        #Files preserve partial output even if a child process still holds the stream open.
        with TemporaryFile() as stdout, TemporaryFile() as stderr:
            process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                cwd=cwd, start_new_session=os.name == "posix",
            )
            code, timed_out, error = _wait(process, timeout, tool_name)
            return ProcessResult(
                code, perf_counter() - started, _read_output(stdout), _read_output(stderr),
                timed_out=timed_out, error=error,
            )
    except FileNotFoundError:
        error = f"{tool_name} executable not found on PATH."
    except (OSError, OverflowError, ValueError) as exc:
        error = f"Could not run {tool_name}: {exc}"
    return ProcessResult(None, perf_counter() - started, error=error)


def run_dafny(arguments: list[str], *, timeout: float) -> ProcessResult:
    """Run the Dafny CLI through the shared process handler."""
    return run_process(["dafny", *arguments], timeout=timeout, tool_name="Dafny")
