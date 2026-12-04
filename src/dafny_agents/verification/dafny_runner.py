"""Run Dafny verification and capture its unparsed output."""

from dataclasses import asdict, dataclass
from os import PathLike
from time import perf_counter

from .._dafny_process import DafnyProcessResult, check_dafny_source, run_dafny


@dataclass(frozen=True)
class VerificationResult(DafnyProcessResult):
    """Output from a Dafny verification run."""


def verify_file(
    path: str | PathLike[str], *, timeout: float = 60, json_output: bool = False
) -> VerificationResult:
    """Verify a source file using Dafny on PATH. The timeout is in seconds."""
    started = perf_counter()
    try:
        source = check_dafny_source(path, timeout)
    except ValueError as exc:
        return VerificationResult(None, perf_counter() - started, error=str(exc))

    arguments = ["verify"]
    if json_output:
        arguments.append("--json-output")
    arguments.append(str(source))
    return VerificationResult(**asdict(run_dafny(arguments, timeout=timeout)))
