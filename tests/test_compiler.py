from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from dafny_agents._dafny_process import DafnyProcessResult
from dafny_agents.fuzzing import CompilationStatus, compile_file


@pytest.fixture
def source_file(tmp_path: Path) -> Path:
    source = tmp_path / "--example program.dfy"
    source.write_bytes(b"method Example() {}\r\n")
    return source


def _python_directory(arguments: list[str]) -> Path:
    output = Path(arguments[arguments.index("--output") + 1])
    return output.with_name(output.stem + "-py")


def _emit_python(arguments: list[str], *, extra: bool = False) -> None:
    target = _python_directory(arguments)
    (target / "_dafny").mkdir(parents=True)
    (target / "_dafny/__init__.py").write_text("# Runtime module", encoding="utf-8")
    (target / "module_.py").write_text("raise RuntimeError('Do not import')", encoding="utf-8")
    if extra:
        (target / "old_module.py").touch()


def test_build_invokes_python_target_and_preserves_output(source_file, tmp_path, monkeypatch):
    monkeypatch.chdir(source_file.parent)
    root = tmp_path / "artifacts with spaces"
    original = source_file.read_bytes()
    process = Mock(wait=Mock(return_value=0))

    def launch(command, *, stdout, stderr, **kwargs):
        _emit_python(command)
        stdout.write(b"Dafny build output\r\n")
        stderr.write(b"Backend warning\n")
        return process

    with (
        patch("subprocess.Popen", side_effect=launch) as popen,
        patch("dafny_agents._dafny_process._attach_windows_job", return_value=None),
    ):
        result = compile_file(source_file.name, root, timeout=2.5)

    assert result.status is CompilationStatus.COMPILED and result.exit_code == 0
    assert not result.timed_out and result.error is None
    assert result.stdout == "Dafny build output\r\n"
    assert result.stderr == "Backend warning\n"
    assert result.elapsed_seconds >= 0
    assert result.output_directory is not None
    assert result.output_directory.parent.parent == root
    assert {file.relative_to(result.output_directory).as_posix() for file in result.generated_files} == {
        "module_.py", "_dafny/__init__.py",
    }
    popen.assert_called_once()
    assert popen.call_args.args == ([
        "dafny", "build", "--target:py", "--no-verify",
        "--output", str(result.output_directory.parent / "program.py"), str(source_file),
    ],)
    process.wait.assert_called_once_with(timeout=2.5)
    assert source_file.read_bytes() == original


@pytest.mark.parametrize("missing_source", [True, False])
def test_invalid_source_or_timeout_does_not_start_build(source_file, tmp_path, missing_source):
    source = tmp_path / "missing.dfy" if missing_source else source_file
    timeout = 60 if missing_source else 0
    root = tmp_path / "output"
    with patch("subprocess.Popen") as popen:
        result = compile_file(source, root, timeout=timeout)

    popen.assert_not_called()
    assert result.status is CompilationStatus.TOOL_ERROR
    assert result.exit_code is None and not root.exists()
    assert result.error and ("missing.dfy" if missing_source else "timeout") in result.error


def test_missing_dafny_does_not_leave_an_attempt_directory(source_file, tmp_path):
    root = tmp_path / "output"
    with patch("subprocess.Popen", side_effect=FileNotFoundError):
        result = compile_file(source_file, root)

    assert result.status is CompilationStatus.TOOL_ERROR
    assert result.exit_code is None
    assert result.error and "not found on PATH" in result.error
    assert result.output_directory is None and not list(root.iterdir())


@pytest.mark.parametrize("exit_code", [2, 3])
def test_source_and_backend_errors_preserve_diagnostics(source_file, tmp_path, exit_code):
    root = tmp_path / "output"

    def fail(arguments, *, timeout):
        _emit_python(arguments)
        return DafnyProcessResult(exit_code, 0.125, "Dafny error\n", "backend details\r\n")

    with patch("dafny_agents.fuzzing.compiler.run_dafny", side_effect=fail):
        result = compile_file(source_file, root)

    assert result.status is CompilationStatus.COMPILATION_FAILED
    assert result.exit_code == exit_code
    assert result.stdout == "Dafny error\n" and result.stderr == "backend details\r\n"
    assert result.elapsed_seconds == 0.125
    assert result.output_directory is None and result.generated_files == ()
    assert not list(root.iterdir())


def test_timeout_discards_partial_files_but_keeps_output(source_file, tmp_path):
    root = tmp_path / "output"

    def time_out(arguments, *, timeout):
        assert timeout == 0.5
        _emit_python(arguments)
        return DafnyProcessResult(None, 0.5, "partial output\n", timed_out=True)

    with patch("dafny_agents.fuzzing.compiler.run_dafny", side_effect=time_out):
        result = compile_file(source_file, root, timeout=0.5)

    assert result.status is CompilationStatus.TIMEOUT
    assert result.timed_out and result.exit_code is None
    assert result.stdout == "partial output\n"
    assert result.output_directory is None and not list(root.iterdir())


def test_output_path_cannot_overwrite_an_existing_file(source_file):
    original = source_file.read_bytes()
    with patch("subprocess.Popen") as popen:
        result = compile_file(source_file, source_file)

    popen.assert_not_called()
    assert result.status is CompilationStatus.TOOL_ERROR
    assert result.error and "build directory" in result.error
    assert source_file.read_bytes() == original


def test_repeated_builds_use_fresh_directories(source_file, tmp_path):
    root = tmp_path / "output"
    extra_modules = iter([True, False])

    def emit(arguments, *, timeout):
        _emit_python(arguments, extra=next(extra_modules))
        return DafnyProcessResult(0, 0.1)

    with patch("dafny_agents.fuzzing.compiler.run_dafny", side_effect=emit):
        first = compile_file(source_file, root)
        second = compile_file(source_file, root)

    assert first.status is second.status is CompilationStatus.COMPILED
    assert first.output_directory != second.output_directory
    assert any(file.name == "old_module.py" and file.is_file() for file in first.generated_files)
    assert all(file.name != "old_module.py" for file in second.generated_files)


def test_success_exit_without_python_artifacts_is_a_tool_error(source_file, tmp_path):
    root = tmp_path / "output"
    with patch("dafny_agents.fuzzing.compiler.run_dafny", return_value=DafnyProcessResult(0, 0.1)):
        result = compile_file(source_file, root)

    assert result.status is CompilationStatus.TOOL_ERROR
    assert result.exit_code == 0
    assert result.error and "generated no Python files" in result.error
    assert result.output_directory is None and not list(root.iterdir())
