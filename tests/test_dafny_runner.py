import os
import signal
import subprocess
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from dafny_agents.verification import verify_file
from dafny_agents.verification.dafny_runner import _stop_process_tree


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
    process = Mock(wait=Mock(return_value=exit_code))

    def launch(command, *, stdout, stderr, **kwargs):
        stdout.write(expected_stdout.encode())
        stderr.write(expected_stderr.encode())
        return process

    expected_stdout, expected_stderr = stdout, stderr

    with (
        patch("subprocess.Popen", side_effect=launch) as popen,
        patch("dafny_agents.verification.dafny_runner._attach_windows_job", return_value=None),
        patch(
            "dafny_agents.verification.dafny_runner.perf_counter",
            side_effect=[10.0, 10.25],
        ),
    ):
        result = verify_file(source_file.name)

    popen.assert_called_once()
    assert popen.call_args.args == (command,)
    assert popen.call_args.kwargs["start_new_session"] == (os.name == "posix")
    assert popen.call_args.kwargs["stdout"].closed
    assert popen.call_args.kwargs["stderr"].closed
    process.wait.assert_called_once_with(timeout=60)
    assert result.exit_code == exit_code
    assert result.stdout == stdout
    assert result.stderr == stderr
    assert result.elapsed_seconds == 0.25
    assert result.timed_out is False
    assert result.error is None


def test_missing_source_does_not_launch_dafny(tmp_path):
    path = tmp_path / "missing.dfy"
    with patch("subprocess.Popen") as run:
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
    with patch("subprocess.Popen", side_effect=error):
        result = verify_file(source_file)

    assert result.exit_code is None
    assert result.timed_out is False
    assert result.error and message in result.error
    assert result.stdout == result.stderr == ""


@pytest.mark.parametrize(
    ("stdout", "stderr"),
    [(b"progress\r\n", b"partial character: \xe2\x82"), (b"", b"")],
)
def test_timeout_keeps_any_partial_output(source_file, stdout, stderr):
    command = ["dafny", "verify", str(source_file)]
    process = Mock(wait=Mock(side_effect=subprocess.TimeoutExpired(command, 1.5)))

    def launch(command, **kwargs):
        kwargs["stdout"].write(stdout)
        kwargs["stderr"].write(stderr)
        return process

    with (
        patch("subprocess.Popen", side_effect=launch),
        patch("dafny_agents.verification.dafny_runner._attach_windows_job", return_value=None),
        patch("dafny_agents.verification.dafny_runner._stop_process_tree", return_value=None) as stop,
    ):
        result = verify_file(source_file, timeout=1.5)

    process.wait.assert_called_once_with(timeout=1.5)
    stop.assert_called_once_with(process, None)
    assert result.exit_code is None
    assert result.timed_out is True
    assert result.error is None
    assert result.stdout.encode("utf-8", errors="surrogateescape") == stdout
    assert result.stderr.encode("utf-8", errors="surrogateescape") == stderr


@pytest.mark.parametrize("timeout", [0, -1, float("inf"), float("nan"), None, True, "1"])
def test_invalid_timeout_does_not_launch_dafny(source_file, timeout):
    with patch("subprocess.Popen") as popen:
        result = verify_file(source_file, timeout=timeout)

    popen.assert_not_called()
    assert result.exit_code is None and not result.timed_out
    assert result.error and "finite, positive" in result.error


def test_inaccessible_source_does_not_launch_dafny(source_file):
    with (
        patch.object(Path, "open", side_effect=PermissionError("access denied")),
        patch("subprocess.Popen") as popen,
    ):
        result = verify_file(source_file)

    popen.assert_not_called()
    assert result.exit_code is None and not result.timed_out
    assert result.error and "Could not read Dafny source file" in result.error


def test_stop_uses_windows_job_when_available():
    job = Mock()
    process = Mock(poll=Mock(return_value=1))

    assert _stop_process_tree(process, job) is None

    job.terminate.assert_called_once()
    process.kill.assert_not_called()
    assert process.wait.call_args.kwargs["timeout"] > 0


@pytest.mark.skipif(os.name != "posix", reason="requires POSIX process groups")
def test_stop_signals_posix_process_group():
    process = Mock(pid=42, poll=Mock(return_value=1))
    with patch("os.killpg") as kill_group:
        assert _stop_process_tree(process, None) is None

    kill_group.assert_called_once_with(42, signal.SIGKILL)
    assert process.wait.call_args.kwargs["timeout"] > 0


@pytest.mark.skipif(os.name != "nt", reason="requires Windows taskkill")
def test_windows_cleanup_fallback_reports_failure_and_kills_dafny():
    process = Mock(pid=42, poll=Mock(return_value=None))
    with patch("subprocess.run", return_value=Mock(returncode=1)) as taskkill:
        error = _stop_process_tree(process, None)

    assert taskkill.call_args.args[0][1:] == ["/PID", "42", "/T", "/F"]
    assert error and "taskkill exit 1" in error
    process.kill.assert_called_once()
    assert process.wait.call_args.kwargs["timeout"] > 0
