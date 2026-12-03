import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from dafny_agents.verification import verify_file


@pytest.fixture
def source_file(tmp_path: Path) -> Path:
    source = tmp_path / "--example program.dfy"
    source.write_text("method Example() {}\n", encoding="utf-8")
    return source


@pytest.mark.parametrize("exit_code", [0, 2, 4])
def test_verify_file_captures_process_result(source_file, monkeypatch, exit_code):
    monkeypatch.chdir(source_file.parent)
    command = ["dafny", "verify", str(source_file)]
    stdout = "\r\nDafny output — source line\r\n"
    stderr = "Dafny diagnostic  \n"
    process = subprocess.CompletedProcess(
        command, exit_code, stdout.encode("utf-8"), stderr.encode("utf-8")
    )

    with (
        patch("subprocess.run", return_value=process) as run,
        patch(
            "dafny_agents.verification.dafny_runner.perf_counter",
            side_effect=[10.0, 10.25],
        ),
    ):
        result = verify_file(source_file.name)

    run.assert_called_once_with(
        command, capture_output=True, check=False, timeout=60
    )
    assert result.exit_code == exit_code
    assert result.stdout == stdout
    assert result.stderr == stderr
    assert result.elapsed_seconds == 0.25
    assert result.timed_out is False
    assert result.error is None


def test_missing_source_does_not_launch_dafny(tmp_path):
    path = tmp_path / "missing.dfy"
    with patch("subprocess.run") as run:
        result = verify_file(path)

    run.assert_not_called()
    assert result.exit_code is None
    assert result.timed_out is False
    assert result.error and "missing.dfy" in result.error
    assert result.stdout == result.stderr == ""


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (FileNotFoundError(), "not found on PATH"),
        (PermissionError("access denied"), "access denied"),
    ],
)
def test_dafny_launch_failure_has_no_process_exit_code(source_file, error, message):
    with patch("subprocess.run", side_effect=error):
        result = verify_file(source_file)

    assert result.exit_code is None
    assert result.timed_out is False
    assert result.error and message in result.error
    assert result.stdout == result.stderr == ""


@pytest.mark.parametrize(
    ("stdout", "stderr"),
    [(b"progress\r\n", b"partial character: \xe2\x82"), (None, None)],
)
def test_timeout_keeps_any_partial_output(source_file, stdout, stderr):
    command = ["dafny", "verify", str(source_file)]
    error = subprocess.TimeoutExpired(command, 1.5, output=stdout, stderr=stderr)
    with patch("subprocess.run", side_effect=error) as run:
        result = verify_file(source_file, timeout=1.5)

    run.assert_called_once_with(
        command, capture_output=True, check=False, timeout=1.5
    )
    assert result.exit_code is None
    assert result.timed_out is True
    assert result.error is None
    assert result.stdout.encode("utf-8", errors="surrogateescape") == (stdout or b"")
    assert result.stderr.encode("utf-8", errors="surrogateescape") == (stderr or b"")
