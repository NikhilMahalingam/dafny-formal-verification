"""Run Dafny verification and capture its unparsed output."""

import subprocess
from dataclasses import dataclass
from os import PathLike
from pathlib import Path
from time import perf_counter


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


def verify_file(
    path: str | PathLike[str], *, timeout: float = 60, json_output: bool = False
) -> VerificationResult:
    """Verify a source file using Dafny on PATH. The timeout is in seconds."""
    started = perf_counter()
    source = Path(path).absolute()
    if not source.is_file():
        return VerificationResult(
            exit_code=None,
            elapsed_seconds=perf_counter() - started,
            error=f"Dafny source file is missing or is not a regular file: {source}",
        )

    command = ["dafny", "verify"]
    if json_output:
        command.append("--json-output")
    command.append(str(source))

    try:
        process = subprocess.run(
            command,
            capture_output=True,
            check=False,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        return VerificationResult(
            exit_code=None,
            elapsed_seconds=perf_counter() - started,
            stdout=_decode_output(exc.stdout),
            stderr=_decode_output(exc.stderr),
            timed_out=True,
        )
    except FileNotFoundError:
        return VerificationResult(
            exit_code=None,
            elapsed_seconds=perf_counter() - started,
            error="Dafny executable not found on PATH.",
        )
    except OSError as exc:
        return VerificationResult(
            exit_code=None,
            elapsed_seconds=perf_counter() - started,
            error=f"Could not start Dafny: {exc}",
        )

    return VerificationResult(
        exit_code=process.returncode,
        elapsed_seconds=perf_counter() - started,
        stdout=_decode_output(process.stdout),
        stderr=_decode_output(process.stderr),
    )
