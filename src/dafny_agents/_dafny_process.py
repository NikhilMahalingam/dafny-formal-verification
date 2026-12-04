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


def _decode_output(data: bytes | None) -> str:
    return (data or b"").decode("utf-8", errors="surrogateescape")


_CLEANUP_TIMEOUT = 3


def _attach_windows_job(pid: int) -> WindowsJob | None:
    from ._windows_job import WindowsJob

    try:
        return WindowsJob(pid)
    except OSError:
        # Restricted Windows environments can reject nested jobs.
        return None


def _stop_process_tree(
    process: subprocess.Popen[bytes], job: WindowsJob | None, tool_name: str = "Dafny"
) -> str | None:
    error = None
    if job is not None:
        try:
            job.terminate()
        except OSError:
            job = None  # Try taskkill if native termination fails.

    try:
        if job is None and os.name == "nt":
            if process.poll() is None:
                windows_root = os.environ.get("SystemRoot")
                taskkill = (
                    str(Path(windows_root) / "System32/taskkill.exe")
                    if windows_root else "taskkill.exe"
                )
                cleanup = subprocess.run(
                    [taskkill, "/PID", str(process.pid), "/T", "/F"],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=_CLEANUP_TIMEOUT,
                )
                if cleanup.returncode:
                    error = f"Could not stop the {tool_name} process tree (taskkill exit {cleanup.returncode})."
            else:
                error = f"{tool_name} exited before Windows could stop its child processes."
        elif job is None:
            os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass  # The process group has already exited.
    except (OSError, subprocess.TimeoutExpired) as exc:
        error = f"Could not stop the {tool_name} process tree: {exc}"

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
        valid_timeout = (
            not isinstance(timeout, bool)
            and isinstance(timeout, (int, float))
            and isfinite(timeout)
            and timeout > 0
        )
    except OverflowError:
        valid_timeout = False
    if not valid_timeout:
        raise ValueError("The timeout must be a finite, positive number of seconds.")


def check_dafny_source(path: str | os.PathLike[str], timeout: float) -> Path:
    """Resolve a readable source path and reject invalid timeout arguments."""
    check_timeout(timeout)
    try:
        source = Path(path).absolute()
        is_file = source.is_file()
    except (OSError, TypeError, ValueError) as exc:
        raise ValueError(f"Could not read Dafny source file: {exc}") from exc
    if not is_file:
        raise ValueError(f"Dafny source file is missing or is not a regular file: {source}")
    try:
        with source.open("rb"):
            pass
    except OSError as exc:
        raise ValueError(f"Could not read Dafny source file: {exc}") from exc
    return source


def run_process(
    command: list[str], *, timeout: float, tool_name: str, cwd: Path | None = None
) -> ProcessResult:
    """Capture unparsed output and stop the process tree on timeout."""
    started = perf_counter()
    try:
        # Files retain partial output without waiting for every child to close a pipe.
        with TemporaryFile() as stdout, TemporaryFile() as stderr:
            try:
                process = subprocess.Popen(
                    command, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                    cwd=cwd, start_new_session=os.name == "posix",
                )
            except FileNotFoundError:
                return ProcessResult(
                    None, perf_counter() - started,
                    error=f"{tool_name} executable not found"
                    + (f": {command[0]}" if os.path.isabs(command[0]) else " on PATH."),
                )
            exit_code = None
            timed_out = False
            error = None
            job = None
            try:
                if os.name == "nt":
                    job = _attach_windows_job(process.pid)
                exit_code = process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                timed_out = True
                error = _stop_process_tree(process, job, tool_name)
            except (OSError, OverflowError, ValueError) as exc:
                cleanup_error = _stop_process_tree(process, job, tool_name)
                error = f"Could not wait for {tool_name}: {exc}"
                if cleanup_error:
                    error += f" {cleanup_error}"
            except BaseException:
                _stop_process_tree(process, job, tool_name)
                raise
            finally:
                if job is not None:
                    job.close()

            stdout.seek(0)
            stderr.seek(0)
            return ProcessResult(
                exit_code=exit_code,
                elapsed_seconds=perf_counter() - started,
                stdout=_decode_output(stdout.read()),
                stderr=_decode_output(stderr.read()),
                timed_out=timed_out,
                error=error,
            )
    except OSError as exc:
        return ProcessResult(
            exit_code=None,
            elapsed_seconds=perf_counter() - started,
            error=f"Could not run {tool_name}: {exc}",
        )


def run_dafny(arguments: list[str], *, timeout: float) -> ProcessResult:
    """Run the Dafny CLI through the shared process handler."""
    return run_process(["dafny", *arguments], timeout=timeout, tool_name="Dafny")
