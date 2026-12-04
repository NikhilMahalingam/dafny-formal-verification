"""Build Dafny's Python target without verifying or running the program."""

from dataclasses import asdict, dataclass, replace
from enum import StrEnum
from os import PathLike
from pathlib import Path
from shutil import rmtree
from tempfile import mkdtemp
from time import perf_counter

from .._dafny_process import DafnyProcessResult, check_dafny_source, run_dafny


class CompilationStatus(StrEnum):
    COMPILED = "COMPILED"
    COMPILATION_FAILED = "COMPILATION_FAILED"
    TIMEOUT = "TIMEOUT"
    TOOL_ERROR = "TOOL_ERROR"


@dataclass(frozen=True, kw_only=True)
class CompilationResult(DafnyProcessResult):
    """Result and artifacts of a single Dafny build."""

    status: CompilationStatus
    output_directory: Path | None = None
    generated_files: tuple[Path, ...] = ()


def compile_file(
    path: str | PathLike[str], output_directory: str | PathLike[str], *, timeout: float = 60
) -> CompilationResult:
    """Build Python files in a fresh subdirectory of the requested output directory."""
    started = perf_counter()
    try:
        source = check_dafny_source(path, timeout)
    except ValueError as exc:
        return CompilationResult(
            None, perf_counter() - started, status=CompilationStatus.TOOL_ERROR, error=str(exc),
        )

    try:
        root = Path(output_directory).absolute()
        root.mkdir(parents=True, exist_ok=True)
        build_dir = Path(mkdtemp(prefix="dafny-", dir=root))
    except (OSError, TypeError, ValueError) as exc:
        return CompilationResult(
            None, perf_counter() - started, status=CompilationStatus.TOOL_ERROR,
            error=f"Could not create a Dafny build directory: {exc}",
        )

    keep_output = False
    try:
        output_file = build_dir / "program.py"
        process = run_dafny(
            ["build", "--target:py", "--no-verify", "--output", str(output_file), str(source)],
            timeout=timeout,
        )
        status = CompilationStatus.TOOL_ERROR
        if process.timed_out:
            status = CompilationStatus.TIMEOUT
        elif process.error is None and process.exit_code in (2, 3):
            status = CompilationStatus.COMPILATION_FAILED
        elif process.error is None and process.exit_code == 0:
            python_dir = build_dir / "program-py"
            files = tuple(sorted(file for file in python_dir.rglob("*") if file.is_file()))
            if any(file.suffix == ".py" for file in files):
                keep_output = True
                return CompilationResult(
                    **asdict(process), status=CompilationStatus.COMPILED,
                    output_directory=python_dir, generated_files=files,
                )
            process = replace(process, error="Dafny exited successfully but generated no Python files.")

        return CompilationResult(**asdict(process), status=status)
    finally:
        if not keep_output:
            rmtree(build_dir, ignore_errors=True)
