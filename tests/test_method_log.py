"""Parsing of Dafny 4.11's ``--log-format csv`` output and ``verify_with_method_log``.

The fixtures are recorded Dafny 4.11.0 output (2026-12-09); the temporary directory in
each recording is replaced by ``/WORK``.
"""

from pathlib import Path

import pytest

from dafny_agents._dafny_process import ProcessResult
from dafny_agents.verification import VerificationResult, VerificationStatus, classify_result
from dafny_agents.verification import method_log
from dafny_agents.verification.method_log import (
    MethodLogError,
    MethodLogOutcome,
    MethodResult,
    parse_method_log,
    strip_results_file_status,
    verify_with_method_log,
)

HEADER = "TestResult.DisplayName,TestResult.Outcome,TestResult.Duration,TestResult.ResourceCount,RandomSeed\n"

# benchmarks/array_max/verified.dfy as candidate.dfy
VERIFIED_STDOUT = (
    '{"type":"status","value":"\\nDafny program verifier finished with 2 verified, 0 errors\\n"}\n'
    '{"type":"status","value":"Results File: /WORK/log.csv"}\n'
)
VERIFIED_CSV = HEADER + (
    "ArrayMax (correctness),Passed,00:00:00.0457453,32751,0\n"
    "ArrayMax (well-formedness),Passed,00:00:00.0443695,11137,0\n"
)

# benchmarks/array_max/incomplete.dfy as candidate.dfy
INCOMPLETE_STDOUT = (
    '{"type":"diagnostic","value":{"location":{"filename":"candidate.dfy","filePath":"candidate.dfy",'
    '"uri":"file:///WORK/candidate.dfy","range":{"start":{"pos":251,"line":5,"character":0},'
    '"end":{"pos":252,"line":5,"character":1}}},"severity":1,"arguments":[],'
    '"defaultFormatMessage":"a postcondition could not be proved on this return path","errorId":null,'
    '"source":"Verifier","relatedInformation":[{"location":{"filename":"candidate.dfy",'
    '"filePath":"candidate.dfy","uri":"file:///WORK/candidate.dfy","range":{"start":{"pos":179,'
    '"line":4,"character":10},"end":{"pos":185,"line":4,"character":16}}},"arguments":[],"errorId":"",'
    '"defaultFormatMessage":"this is the postcondition that could not be proved"}]}}\n'
    '{"type":"status","value":"\\nDafny program verifier finished with 1 verified, 1 error\\n"}\n'
    '{"type":"status","value":"Results File: /WORK/log.csv"}\n'
)
INCOMPLETE_CSV = HEADER + (
    "ArrayMax (correctness),Failed,00:00:00.0603163,22769,0\n"
    "ArrayMax (well-formedness),Passed,00:00:00.0438815,11137,0\n"
)

# `function Half(x: int): int requires x > 0 { 10 / x }` plus `method M() { }`:
# the summary says "1 verified" but M has no row.
EMPTY_METHOD_STDOUT = (
    '{"type":"status","value":"\\nDafny program verifier finished with 1 verified, 0 errors\\n"}\n'
    '{"type":"status","value":"Results File: /WORK/log.csv"}\n'
)
EMPTY_METHOD_CSV = HEADER + "Half (well-formedness),Passed,00:00:00.0335017,3053,0\n"

# `method M() returns (r: int) { r := undefinedName; }`: the log has only its header.
RESOLUTION_STDOUT = (
    '{"type":"diagnostic","value":{"location":{"filename":"candidate.dfy","filePath":"candidate.dfy",'
    '"uri":"file:///WORK/candidate.dfy","range":{"start":{"pos":37,"line":3,"character":7},'
    '"end":{"pos":50,"line":3,"character":20}}},"severity":1,"arguments":["undefinedName"],'
    '"defaultFormatMessage":"unresolved identifier: {0}","errorId":null,"source":"Resolver",'
    '"relatedInformation":[]}}\n'
    '{"type":"status","value":"1 resolution/type errors detected in candidate.dfy"}\n'
    '{"type":"status","value":"Results File: /WORK/log.csv"}\n'
)


@pytest.fixture(autouse=True)
def _no_real_dafny(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("unit tests must not start Dafny")

    monkeypatch.setattr(method_log, "run_dafny", refuse)


def test_parse_recorded_verified_log():
    assert parse_method_log(VERIFIED_CSV) == (
        MethodResult("ArrayMax", "correctness", "Passed"),
        MethodResult("ArrayMax", "well-formedness", "Passed"),
    )


def test_parse_recorded_failed_and_empty_logs():
    rows = parse_method_log(INCOMPLETE_CSV)
    assert [(row.kind, row.passed) for row in rows] == [("correctness", False), ("well-formedness", True)]
    assert parse_method_log(EMPTY_METHOD_CSV) == (MethodResult("Half", "well-formedness", "Passed"),)
    assert parse_method_log(HEADER) == ()


def test_parse_accepts_bom_crlf_and_names_with_parentheses_or_primes():
    rows = "M' (correctness),Passed,0,1,0\r\nF(x) (correctness),Failed,0,1,0\r\n"
    text = "\ufeff" + HEADER.replace("\n", "\r\n") + rows
    assert parse_method_log(text) == (
        MethodResult("M'", "correctness", "Passed"), MethodResult("F(x)", "correctness", "Failed"),
    )


@pytest.mark.parametrize("text", [
    "",
    "Name,Outcome\nM (correctness),Passed\n",
    HEADER + "M,Passed,0,1,0\n",
    HEADER + " (correctness),Passed,0,1,0\n",
    HEADER + "M (correctness),,0,1,0\n",
])
def test_parse_rejects_unexpected_logs(text):
    with pytest.raises(MethodLogError):
        parse_method_log(text)


def test_results_file_status_breaks_classification_until_stripped():
    raw = VerificationResult(0, 1.0, stdout=VERIFIED_STDOUT)
    assert classify_result(raw).status is VerificationStatus.UNKNOWN
    stripped = strip_results_file_status(VERIFIED_STDOUT)
    assert "Results File" not in stripped and "/WORK" not in stripped
    assert classify_result(VerificationResult(0, 1.0, stdout=stripped)).status is VerificationStatus.VERIFIED


def test_strip_keeps_every_other_line():
    assert strip_results_file_status(INCOMPLETE_STDOUT) == "\n".join(INCOMPLETE_STDOUT.split("\n")[:2] + [""])
    assert strip_results_file_status("not json\n") == "not json\n"


@pytest.mark.parametrize(("rows", "expected"), [
    (VERIFIED_CSV, True),
    (INCOMPLETE_CSV, False),
    (EMPTY_METHOD_CSV, False),
    (HEADER + "ArrayMax (well-formedness),Passed,0,1,0\n", False),  # contract only, no body proof
    (HEADER + "ArrayMax (correctness),Passed,0,1,0\nArrayMax (well-formedness),Failed,0,1,0\n", False),
])
def test_method_verified_needs_a_passed_correctness_row_and_no_failure(rows, expected):
    outcome = classify_result(VerificationResult(0, 1.0))
    assert MethodLogOutcome(outcome, parse_method_log(rows)).method_verified("ArrayMax") is expected
    assert MethodLogOutcome(outcome, None).method_verified("ArrayMax") is None


def _fake_dafny(monkeypatch, stdout, exit_code, csv_text):
    calls = []

    def run(arguments, *, timeout):
        calls.append((arguments, timeout))
        option = arguments[arguments.index("--log-format") + 1]
        assert option.startswith("csv;LogFileName=")
        if csv_text is not None:
            Path(option.removeprefix("csv;LogFileName=")).write_text(csv_text, encoding="utf-8")
        return ProcessResult(exit_code, 0.5, stdout=stdout, stderr="")

    monkeypatch.setattr(method_log, "run_dafny", run)
    return calls


@pytest.mark.parametrize(("stdout", "code", "csv_text", "status", "verified"), [
    (VERIFIED_STDOUT, 0, VERIFIED_CSV, VerificationStatus.VERIFIED, True),
    (INCOMPLETE_STDOUT, 4, INCOMPLETE_CSV, VerificationStatus.VERIFICATION_FAILED, False),
    (EMPTY_METHOD_STDOUT, 0, EMPTY_METHOD_CSV, VerificationStatus.VERIFIED, False),
    (RESOLUTION_STDOUT, 2, HEADER, VerificationStatus.RESOLUTION_ERROR, False),
])
def test_verify_with_method_log_on_recorded_runs(monkeypatch, tmp_path, stdout, code, csv_text, status,
                                                  verified):
    source = tmp_path / "candidate.dfy"
    source.write_text("method M() { }\n", encoding="utf-8")
    calls = _fake_dafny(monkeypatch, stdout, code, csv_text)
    result = verify_with_method_log(source, timeout=7)
    arguments, timeout = calls[0]
    assert arguments[:3] == ["verify", "--json-output", "--log-format"]
    assert arguments[-1] == str(source.absolute()) and timeout == 7
    log_path = Path(arguments[3].removeprefix("csv;LogFileName="))
    assert log_path.parent != tmp_path and not log_path.exists()  # its own temporary directory
    assert result.outcome.status is status
    assert "Results File" not in result.outcome.raw.stdout
    assert result.method_verified("ArrayMax") is verified


def test_missing_log_gives_no_methods(monkeypatch, tmp_path):
    source = tmp_path / "candidate.dfy"
    source.write_text("method M() { }\n", encoding="utf-8")
    parse_error = '{"type":"status","value":"1 parse errors detected in candidate.dfy"}\n'
    _fake_dafny(monkeypatch, parse_error, 2, None)
    assert verify_with_method_log(source).methods is None


def test_unreadable_log_gives_no_methods(monkeypatch, tmp_path):
    source = tmp_path / "candidate.dfy"
    source.write_text("method M() { }\n", encoding="utf-8")
    _fake_dafny(monkeypatch, VERIFIED_STDOUT, 0, "garbage\n")
    result = verify_with_method_log(source)
    assert result.methods is None and result.outcome.status is VerificationStatus.VERIFIED


def test_missing_source_is_a_tool_error_without_running_dafny(tmp_path):
    result = verify_with_method_log(tmp_path / "absent.dfy")
    assert result.outcome.status is VerificationStatus.TOOL_ERROR and result.methods is None
