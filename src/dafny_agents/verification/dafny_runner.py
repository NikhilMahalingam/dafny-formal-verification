"""Run Dafny verification and capture its unparsed output."""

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
class VerificationResult:
    """Output from a Dafny run, with no exit code if it could not complete."""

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
    process: subprocess.Popen[bytes], job: WindowsJob | None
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
                    error = f"Could not stop the Dafny process tree (taskkill exit {cleanup.returncode})."
            else:
                error = "Dafny exited before Windows could stop its child processes."
        elif job is None:
            os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass  # The process group has already exited.
    except (OSError, subprocess.TimeoutExpired) as exc:
        error = f"Could not stop the Dafny process tree: {exc}"

    try:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=_CLEANUP_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return f"Could not stop or reap the Dafny process: {exc}"
    return error


def verify_file(
    path: str | os.PathLike[str], *, timeout: float = 60, json_output: bool = False
) -> VerificationResult:
    """Verify a source file using Dafny on PATH. The timeout is in seconds."""
    started = perf_counter()
    try:
        if (
            isinstance(timeout, bool) or not isinstance(timeout, (int, float))
            or not isfinite(timeout) or timeout <= 0
        ):
            raise ValueError
    except (TypeError, ValueError, OverflowError):
        return VerificationResult(
            None, perf_counter() - started,
            error="The timeout must be a finite, positive number of seconds.",
        )

    try:
        source = Path(path).absolute()
        if not source.is_file():
            return VerificationResult(
                None, perf_counter() - started,
                error=f"Dafny source file is missing or is not a regular file: {source}",
            )
        with source.open("rb"):
            pass
    except (OSError, TypeError, ValueError) as exc:
        return VerificationResult(
            None, perf_counter() - started, error=f"Could not read Dafny source file: {exc}",
        )

    command = ["dafny", "verify"]
    if json_output:
        command.append("--json-output")
    command.append(str(source))

    try:
        # Files retain partial output without waiting for every child to close a pipe.
        with TemporaryFile() as stdout, TemporaryFile() as stderr:
            try:
                process = subprocess.Popen(
                    command, stdin=subprocess.DEVNULL, stdout=stdout, stderr=stderr,
                    start_new_session=os.name == "posix",
                )
            except FileNotFoundError:
                return VerificationResult(
                    None, perf_counter() - started, error="Dafny executable not found on PATH.",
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
                error = _stop_process_tree(process, job)
            except (OSError, OverflowError, ValueError) as exc:
                cleanup_error = _stop_process_tree(process, job)
                error = f"Could not wait for Dafny: {exc}"
                if cleanup_error:
                    error += f" {cleanup_error}"
            except BaseException:
                _stop_process_tree(process, job)
                raise
            finally:
                if job is not None:
                    job.close()

            stdout.seek(0)
            stderr.seek(0)
            return VerificationResult(
                exit_code=exit_code,
                elapsed_seconds=perf_counter() - started,
                stdout=_decode_output(stdout.read()),
                stderr=_decode_output(stderr.read()),
                timed_out=timed_out,
                error=error,
            )
    except OSError as exc:
        return VerificationResult(
            exit_code=None,
            elapsed_seconds=perf_counter() - started,
            error=f"Could not run Dafny: {exc}",
        )
