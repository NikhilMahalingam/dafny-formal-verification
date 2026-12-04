import json
from unittest.mock import Mock, patch

import pytest

from dafny_agents.verification import (
    VerificationResult,
    VerificationStatus,
    classify_result,
    verify_file_structured,
)


def _summary(verified, errors, suffix=""):
    return json.dumps({
        "type": "status",
        "value": f"\nDafny program verifier finished with {verified} verified, {errors} errors{suffix}\n",
    })


def _diagnostic(message, *, source="Verifier", arguments=(), column=0, severity=1):
    return json.dumps({
        "type": "diagnostic",
        "value": {
            "source": source,
            "severity": severity,
            "defaultFormatMessage": message,
            "arguments": list(arguments),
            "location": {
                "filename": "candidate.dfy",
                "range": {"start": {"line": 5, "character": column}},
            },
        },
    })


def test_structured_verification_requests_json_and_preserves_raw_result(tmp_path):
    source = tmp_path / "candidate.dfy"
    source.touch()
    command = ["dafny", "verify", "--json-output", str(source)]
    stdout = "\r\n".join([
        _diagnostic("An informational note", severity=3),
        _summary(1, 0),
        "",
    ])
    stderr = "\r\n"
    process = Mock(wait=Mock(return_value=0))

    def launch(command, **kwargs):
        kwargs["stdout"].write(stdout.encode())
        kwargs["stderr"].write(stderr.encode())
        return process

    with (
        patch("subprocess.Popen", side_effect=launch) as popen,
        patch("dafny_agents.verification.dafny_runner._attach_windows_job", return_value=None),
    ):
        outcome = verify_file_structured(source, timeout=8)

    popen.assert_called_once()
    assert popen.call_args.args == (command,)
    process.wait.assert_called_once_with(timeout=8)
    assert outcome.status is VerificationStatus.VERIFIED
    assert (outcome.verified_count, outcome.error_count) == (1, 0)
    assert outcome.diagnostics == ()
    assert (outcome.raw.stdout, outcome.raw.stderr) == (stdout, stderr)


@pytest.mark.parametrize(
    ("message", "category"),
    [
        ("a postcondition could not be proved on this return path", "postcondition"),
        ("this loop invariant could not be proved on entry", "invariant_initialization"),
        ("this invariant could not be proved to be maintained by the loop", "invariant_maintenance"),
        ("assertion might not hold", "assertion"),
        ("index out of range", "bounds"),
        ("decreases clause might not decrease", "termination"),
        ("a precondition for this call could not be proved", "precondition"),
        ("an unfamiliar proof obligation failed", "verification"),
    ],
)
def test_classifies_proof_diagnostics(message, category):
    raw = VerificationResult(4, 0.1, _diagnostic(message) + "\n" + _summary(0, 1))
    outcome = classify_result(raw)

    assert outcome.status is VerificationStatus.VERIFICATION_FAILED
    assert outcome.raw is raw
    assert (outcome.verified_count, outcome.error_count) == (0, 1)
    (diagnostic,) = outcome.diagnostics
    assert (diagnostic.message, diagnostic.category) == (message, category)
    assert (diagnostic.filename, diagnostic.line, diagnostic.column) == (
        "candidate.dfy", 5, 0
    )


def test_keeps_multiple_diagnostics_in_order_across_streams():
    stdout = _diagnostic("assertion might not hold", column=2)
    stderr = _diagnostic("index out of range", column=17) + "\n" + _summary(1, 2)
    outcome = classify_result(VerificationResult(4, 0.1, stdout, stderr))

    assert outcome.status is VerificationStatus.VERIFICATION_FAILED
    assert outcome.error_count == 2
    assert [(d.category, d.column) for d in outcome.diagnostics] == [
        ("assertion", 2), ("bounds", 17)
    ]


@pytest.mark.parametrize(
    ("source", "status", "category"),
    [
        ("Parser", VerificationStatus.SYNTAX_ERROR, "syntax"),
        ("Resolver", VerificationStatus.RESOLUTION_ERROR, "resolution"),
    ],
)
def test_distinguishes_frontend_errors_with_the_same_exit_code(source, status, category):
    stdout = _diagnostic("invalid {1} for {0}", source=source, arguments=("int", "bool"))
    outcome = classify_result(VerificationResult(2, 0.1, stdout))

    assert outcome.status is status
    assert outcome.verified_count is None
    assert outcome.error_count == 1
    (diagnostic,) = outcome.diagnostics
    assert diagnostic.message == "invalid bool for int"
    assert diagnostic.category == category


def test_subprocess_timeout_takes_priority_over_partial_output():
    raw = VerificationResult(None, 0.5, stdout='{"type":', timed_out=True)
    outcome = classify_result(raw)

    assert outcome.status is VerificationStatus.TIMEOUT
    assert outcome.timeout_origin == "subprocess"
    assert outcome.raw is raw


def test_solver_timeout_is_not_a_proof_failure():
    stdout = (
        _diagnostic("Verification of 'Example' timed out after 1 seconds.")
        + "\n" + _summary(1, 0, ", 1 time out")
    )
    outcome = classify_result(VerificationResult(4, 1.0, stdout))

    assert outcome.status is VerificationStatus.TIMEOUT
    assert outcome.timeout_origin == "dafny"
    assert not outcome.raw.timed_out
    assert outcome.diagnostics[0].category == "timeout"
    assert (outcome.verified_count, outcome.error_count) == (1, 0)


def test_missing_dafny_is_a_tool_error(tmp_path):
    source = tmp_path / "candidate.dfy"
    source.touch()
    with patch("subprocess.Popen", side_effect=FileNotFoundError):
        outcome = verify_file_structured(source)

    assert outcome.status is VerificationStatus.TOOL_ERROR
    assert outcome.raw.exit_code is None
    assert outcome.raw.error and "not found on PATH" in outcome.raw.error


def test_command_line_error_is_a_tool_error():
    outcome = classify_result(VerificationResult(1, 0.1, stderr="Unrecognized option"))
    assert outcome.status is VerificationStatus.TOOL_ERROR


def test_internal_error_with_verification_exit_code_is_a_tool_error():
    raw = VerificationResult(4, 0.1, stderr="Unhandled exception. System.Exception: solver failed")
    outcome = classify_result(raw)

    assert outcome.status is VerificationStatus.TOOL_ERROR
    assert outcome.raw is raw


def test_missing_solver_reported_by_verifier_is_a_tool_error():
    report = json.loads(_diagnostic("Z3 not found at solver.exe"))
    report["value"]["location"]["filename"] = None
    raw = VerificationResult(4, 0.1, json.dumps(report))
    outcome = classify_result(raw)

    assert outcome.status is VerificationStatus.TOOL_ERROR
    assert outcome.diagnostics[0].category == "tool"


@pytest.mark.parametrize(
    ("exit_code", "stdout"),
    [
        (0, ""),
        (0, '{"type":'),
        (0, _summary(1, 0) + '\n{"type":'),
        (0, _summary(0, 1)),
        (0, _summary(1, 0) + "\n" + _diagnostic("assertion might not hold")),
        (0, _summary(1, 0) + "\n" + json.dumps({
            "type": "status", "value": "Dafny program verifier did not attempt verification",
        })),
        (0, _summary("9" * 5_000, 0)),
        (2, "Unrecognized front-end output"),
        (4, _summary(0, 0, ", 1 inconclusive")),
        (5, _summary(1, 0)),
    ],
)
def test_unknown_output_is_never_verified(exit_code, stdout):
    raw = VerificationResult(exit_code, 0.1, stdout)
    outcome = classify_result(raw)

    assert outcome.status is VerificationStatus.UNKNOWN
    assert outcome.raw is raw
