import json
from pathlib import Path
from unittest.mock import patch

import pytest

from dafny_agents._dafny_process import ProcessResult
from dafny_agents.fuzzing import CompilationResult, CompilationStatus, ExecutionStatus, execute_program


@pytest.fixture
def artifacts(tmp_path: Path) -> Path:
    compiled = tmp_path / "artifacts with spaces"
    (compiled / "_dafny").mkdir(parents=True)
    (compiled / "System_").mkdir()
    (compiled / "_dafny/__init__.py").touch()
    (compiled / "System_/__init__.py").touch()
    (compiled / "module_.py").write_text("raise RuntimeError('Do not import in parent')", encoding="utf-8")
    return compiled


def test_return_value_is_separate_from_program_output(artifacts):
    raw_stdout = '{"status":"EXECUTED","value":999}\r\n'

    def run(command, *, timeout, tool_name, cwd):
        assert timeout == 2.5
        assert "-I" in command
        assert Path(command[-3]) == artifacts
        request = Path(command[-2])
        assert request.parent == cwd
        assert json.loads(request.read_text(encoding="utf-8")) == {
            "method": "LinearSearch", "arguments": [[2, 4, 6], 6],
        }
        Path(command[-1]).write_text('{"status":"EXECUTED","value":2}', encoding="utf-8")
        return ProcessResult(0, 0.1, raw_stdout, "program stderr\n")

    compiled = CompilationResult(0, 0.5, status=CompilationStatus.COMPILED, output_directory=artifacts)
    with patch("dafny_agents.fuzzing.executor.run_process", side_effect=run) as process:
        outcome = execute_program(compiled, "LinearSearch", ([2, 4, 6], 6), timeout=2.5)

    assert outcome.status is ExecutionStatus.EXECUTED
    assert outcome.returned_value == 2 and outcome.exit_code == 0
    assert outcome.stdout == raw_stdout and outcome.stderr == "program stderr\n"
    assert outcome.elapsed_seconds == 0.1
    assert not process.call_args.kwargs["cwd"].exists()


@pytest.mark.parametrize("failed_build", [True, False])
def test_missing_artifacts_or_failed_build_are_tool_errors(tmp_path, failed_build):
    compiled = (
        CompilationResult(2, 0.1, status=CompilationStatus.COMPILATION_FAILED)
        if failed_build else tmp_path / "missing"
    )
    with patch("dafny_agents.fuzzing.executor.run_process") as process:
        outcome = execute_program(compiled, "MaxInteger", (5, 3))

    process.assert_not_called()
    assert outcome.status is ExecutionStatus.TOOL_ERROR and outcome.error
    assert outcome.exit_code is None


@pytest.mark.parametrize(
    ("method", "args"), [("bad.name", (5, 3)), ("MaxInteger", "53"), ("MaxInteger", (object(), 3))]
)
def test_invalid_request_does_not_start_worker(artifacts, method, args):
    with patch("dafny_agents.fuzzing.executor.run_process") as process:
        outcome = execute_program(artifacts, method, args)

    process.assert_not_called()
    assert outcome.status is ExecutionStatus.ADAPTER_ERROR and outcome.error


@pytest.mark.parametrize(
    ("exit_code", "reply", "status"),
    [
        (2, '{"status":"ADAPTER_ERROR","error":"Unsupported benchmark method"}', ExecutionStatus.ADAPTER_ERROR),
        (3, '{"status":"RUNTIME_ERROR","error":"IndexError: bad index"}', ExecutionStatus.RUNTIME_ERROR),
        (0, "", ExecutionStatus.TOOL_ERROR),
        (0, '{"status":', ExecutionStatus.TOOL_ERROR),
        (0, '{"status":"EXECUTED","value":true}', ExecutionStatus.TOOL_ERROR),
        (3, '{"status":"EXECUTED","value":5}', ExecutionStatus.TOOL_ERROR),
    ],
)
def test_worker_errors_and_malformed_responses(artifacts, exit_code, reply, status):
    def run(command, **kwargs):
        if reply:
            Path(command[-1]).write_text(reply, encoding="utf-8")
        return ProcessResult(exit_code, 0.15, "partial output\n", "diagnostic\n")

    with patch("dafny_agents.fuzzing.executor.run_process", side_effect=run):
        outcome = execute_program(artifacts, "MaxInteger", (5, 3))

    assert outcome.status is status
    assert outcome.returned_value is None and outcome.error
    assert outcome.exit_code == exit_code
    assert outcome.stdout == "partial output\n" and outcome.stderr == "diagnostic\n"


def test_timeout_preserves_partial_output(artifacts):
    process = ProcessResult(None, 0.25, "started\n", "partial stderr", timed_out=True)
    with patch("dafny_agents.fuzzing.executor.run_process", return_value=process) as run:
        outcome = execute_program(artifacts, "MaxInteger", [1, 2], timeout=0.25)

    assert outcome.status is ExecutionStatus.TIMEOUT and outcome.timed_out
    assert outcome.exit_code is None and outcome.returned_value is None
    assert outcome.stdout == "started\n" and outcome.stderr == "partial stderr"
    assert not run.call_args.kwargs["cwd"].exists()
