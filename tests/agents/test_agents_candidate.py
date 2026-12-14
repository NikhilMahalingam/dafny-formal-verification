"""Unit tests for candidate evaluation with every Dafny-calling function stubbed."""

import json
import subprocess
from hashlib import sha256
from pathlib import Path

import pytest

from dafny_agents import _dafny_process
from dafny_agents.agents import candidate
from dafny_agents.agents.candidate import (
    CandidateVerdict,
    VacuityStatus,
    check_contract_vacuity,
    contract_probe,
    evaluate_candidate,
    find_target_method,
)
from dafny_agents.safeguards import specification
from dafny_agents.safeguards.integrity import IntegrityCheck
from dafny_agents.safeguards.specification import FrozenSpecification, SpecificationCheck
from dafny_agents.verification import VerificationResult, VerificationStatus, classify_result
from dafny_agents.verification import method_log
from dafny_agents.verification.method_log import MethodLogOutcome, MethodResult

SOURCE = """\
method ArrayMax(values: array<int>) returns (maximum: int)
  requires values.Length > 0
  ensures forall index :: 0 <= index < values.Length ==> values[index] <= maximum
{
  maximum := values[0];
}
"""
FROZEN = FrozenSpecification(
    method_name="ArrayMax",
    signature="method ArrayMax(values: array<int>) returns (maximum: int)",
    clauses=(
        ("requires", "requires values.Length > 0"),
        ("ensures", "ensures forall index :: 0 <= index < values.Length ==> values[index] <= maximum"),
    ),
    dependencies=(),
    sha256="0" * 64,
)
TEMP_PATH = "/tmp/dafny-specification-abc123/source.dfy"
WINDOWS_TEMP = r"C:\Users\x\AppData\Local\Temp\dafny-candidate-q1\candidate.dfy"
SUMMARY = "Dafny program verifier finished with {} verified, {} errors"


def _status(text):
    return json.dumps({"type": "status", "value": text})


def _diagnostic(message, source="Verifier", line=5):
    return json.dumps({"type": "diagnostic", "value": {
        "source": source, "severity": 1, "defaultFormatMessage": message,
        "location": {"filename": WINDOWS_TEMP, "range": {"start": {"line": line, "character": 2}}},
    }})


def _outcome(code, *lines, timed_out=False, error=None):
    raw = VerificationResult(code, 1.0, stdout="\n".join(lines), stderr="", timed_out=timed_out, error=error)
    return classify_result(raw)


VERIFIED = _outcome(0, _status(SUMMARY.format(2, 0)))
FAILED = _outcome(4, _diagnostic(f"a postcondition could not be proved; see {WINDOWS_TEMP}"),
                  _status(SUMMARY.format(1, 1)))
SYNTAX = _outcome(2, _diagnostic("invalid statement", source="Parser"), _status("1 parse errors detected"))
RESOLUTION = _outcome(2, _diagnostic("unresolved identifier: x", source="Resolver"),
                      _status("1 resolution/type errors detected"))
TIMEOUT = _outcome(None, timed_out=True, error=f"Dafny timed out on {TEMP_PATH}")
TOOL = _outcome(None, error=f"Dafny executable not found: {TEMP_PATH}")
UNKNOWN = _outcome(0, _status(SUMMARY.format(2, 0)), _status("something else"))
PASSED_ROWS = (MethodResult("ArrayMax", "correctness", "Passed"),
               MethodResult("ArrayMax", "well-formedness", "Passed"))


@pytest.fixture(autouse=True)
def no_dafny(monkeypatch):
    """Nothing in this file may start a process; every Dafny entry point is stubbed."""
    def refuse(*args, **kwargs):
        raise AssertionError("unit tests must not start Dafny")

    for module in (_dafny_process, specification, method_log):
        monkeypatch.setattr(module, "run_dafny", refuse)
    monkeypatch.setattr(specification, "freeze_specification", refuse)
    monkeypatch.setattr(subprocess, "Popen", refuse)


class Stubs:
    """Records the order of calls to the stubbed checks."""

    def __init__(self, monkeypatch):
        self.calls = []
        self.integrity = IntegrityCheck(True, ())
        self.fingerprints = {}
        self.specification = SpecificationCheck(True)
        self.run = MethodLogOutcome(VERIFIED, PASSED_ROWS)
        self.verified_files = []
        monkeypatch.setattr(candidate, "check_integrity", self._check_integrity)
        monkeypatch.setattr(candidate, "executable_fingerprint", self._fingerprint)
        monkeypatch.setattr(candidate, "check_specification", self._check_specification)
        monkeypatch.setattr(candidate, "verify_with_method_log", self._verify)

    def _check_integrity(self, source):
        self.calls.append("integrity")
        return self.integrity

    def _fingerprint(self, source):
        self.calls.append("fingerprint")
        value = self.fingerprints.get(source, (source,))
        if isinstance(value, Exception):
            raise value
        return value

    def _check_specification(self, frozen, source):
        self.calls.append("specification")
        return self.specification

    def _verify(self, path, *, timeout):
        self.calls.append("dafny")
        path = Path(path)
        self.verified_files.append((path.name, path.read_bytes(), path.parent, timeout))
        return self.run


@pytest.fixture
def stubs(monkeypatch):
    return Stubs(monkeypatch)


def _no_leak(feedback):
    for fragment in ("/tmp", "Temp", "dafny-", "source.dfy", "\\", "AppData"):
        assert fragment not in feedback


def test_verified_runs_every_step_in_order(stubs):
    result = evaluate_candidate(SOURCE, frozen_contract=FROZEN, preserve_executable_of=SOURCE, timeout=9)
    assert result.verdict is CandidateVerdict.VERIFIED
    assert stubs.calls == ["integrity", "fingerprint", "fingerprint", "specification", "dafny"]
    assert result.source_sha256 == sha256(SOURCE.encode()).hexdigest()
    assert result.specification == SpecificationCheck(True) and result.outcome is VERIFIED
    assert result.target_method == "ArrayMax" and result.feedback == candidate.VERIFIED_FEEDBACK
    name, data, directory, timeout = stubs.verified_files[0]
    assert name == "candidate.dfy" and data == SOURCE.encode() and timeout == 9
    assert not directory.exists()  # the temporary directory is removed


def test_without_contract_or_preservation_only_integrity_and_dafny_run(stubs):
    result = evaluate_candidate(SOURCE, frozen_contract=None)
    assert result.verdict is CandidateVerdict.VERIFIED and result.specification is None
    assert stubs.calls == ["integrity", "dafny"]
    assert result.target_method == "ArrayMax"  # the single method in the source


def test_integrity_violation_stops_before_anything_else(stubs):
    stubs.integrity = IntegrityCheck(False, ("assume statement at 5:3", "attribute {:verify false} at 1:8"))
    result = evaluate_candidate(SOURCE, frozen_contract=FROZEN, preserve_executable_of="other")
    assert result.verdict is CandidateVerdict.INTEGRITY_VIOLATION
    assert stubs.calls == ["integrity"]
    assert result.outcome is None and result.specification is None
    assert "assume statement at 5:3" in result.feedback and "{:verify false}" in result.feedback


def test_executable_change_stops_before_the_contract_and_dafny(stubs):
    stubs.fingerprints = {SOURCE: ("a",), "original": ("b",)}
    result = evaluate_candidate(SOURCE, frozen_contract=FROZEN, preserve_executable_of="original")
    assert result.verdict is CandidateVerdict.EXECUTABLE_CHANGED
    assert stubs.calls == ["integrity", "fingerprint", "fingerprint"]
    assert result.feedback == candidate.EXECUTABLE_FEEDBACK and result.outcome is None


def test_equal_fingerprints_continue(stubs):
    stubs.fingerprints = {SOURCE: ("same",), "original": ("same",)}
    result = evaluate_candidate(SOURCE, frozen_contract=None, preserve_executable_of="original")
    assert result.verdict is CandidateVerdict.VERIFIED


def test_uncomparable_fingerprint_fails_closed(stubs):
    stubs.fingerprints = {SOURCE: ValueError("unbalanced { at /tmp/x.dfy")}
    result = evaluate_candidate(SOURCE, frozen_contract=FROZEN, preserve_executable_of="original")
    assert result.verdict is CandidateVerdict.EXECUTABLE_CHANGED
    assert "dafny" not in stubs.calls and "specification" not in stubs.calls
    _no_leak(result.feedback)


def test_contract_change_names_the_changed_parts_and_skips_dafny(stubs):
    stubs.specification = SpecificationCheck(False, ("ensures", "dependency:IsSorted"))
    result = evaluate_candidate(SOURCE, frozen_contract=FROZEN)
    assert result.verdict is CandidateVerdict.CONTRACT_CHANGED
    assert stubs.calls == ["integrity", "specification"]
    assert "(ensures, dependency:IsSorted)" in result.feedback
    assert result.specification is stubs.specification and result.outcome is None


def test_contract_check_error_stays_out_of_feedback(stubs):
    error = f"Dafny could not resolve the source: {TEMP_PATH}(3,7): Error: unresolved identifier: x"
    stubs.specification = SpecificationCheck(False, error=error)
    result = evaluate_candidate(SOURCE, frozen_contract=FROZEN)
    assert result.verdict is CandidateVerdict.CONTRACT_CHECK_UNAVAILABLE
    assert stubs.calls == ["integrity", "specification"]
    assert result.specification.error == error  # kept in the record
    assert result.feedback == candidate.CONTRACT_UNAVAILABLE_FEEDBACK
    _no_leak(result.feedback)


@pytest.mark.parametrize(("outcome", "verdict"), [
    (FAILED, CandidateVerdict.VERIFICATION_FAILED),
    (SYNTAX, CandidateVerdict.SYNTAX_ERROR),
    (RESOLUTION, CandidateVerdict.RESOLUTION_ERROR),
    (TIMEOUT, CandidateVerdict.TIMEOUT),
    (TOOL, CandidateVerdict.TOOL_ERROR),
    (UNKNOWN, CandidateVerdict.UNKNOWN),
])
def test_dafny_statuses_map_to_verdicts_with_scrubbed_feedback(stubs, outcome, verdict):
    stubs.run = MethodLogOutcome(outcome, None)
    result = evaluate_candidate(SOURCE, frozen_contract=FROZEN)
    assert result.verdict is verdict and result.outcome is outcome
    assert result.target_method is None
    _no_leak(result.feedback)


def test_failure_feedback_comes_from_diagnostic_views(stubs):
    stubs.run = MethodLogOutcome(FAILED, (MethodResult("ArrayMax", "correctness", "Failed"),))
    result = evaluate_candidate(SOURCE, frozen_contract=FROZEN)
    assert result.feedback.startswith("Dafny could not verify the program.\n1. candidate.dfy line 5")
    assert "a postcondition could not be proved; see candidate.dfy" in result.feedback
    assert "5 |   maximum := values[0];" in result.feedback  # the pointed-to source line
    _no_leak(result.feedback)


def test_tool_error_feedback_is_fixed(stubs):
    stubs.run = MethodLogOutcome(TOOL, None)
    result = evaluate_candidate(SOURCE, frozen_contract=None)
    assert result.feedback == candidate.TOOL_ERROR_FEEDBACK
    assert TEMP_PATH in result.outcome.raw.error  # only in the record


@pytest.mark.parametrize("rows", [
    (),
    (MethodResult("ArrayMax", "well-formedness", "Passed"),),
    (MethodResult("Helper", "correctness", "Passed"),),
])
def test_verified_file_without_a_target_row_has_no_obligations(stubs, rows):
    stubs.run = MethodLogOutcome(VERIFIED, rows)
    result = evaluate_candidate(SOURCE, frozen_contract=FROZEN)
    assert result.verdict is CandidateVerdict.NO_OBLIGATIONS
    assert "ArrayMax" in result.feedback and result.target_method == "ArrayMax"


@pytest.mark.parametrize("methods", [
    None,  # no readable log
    (MethodResult("ArrayMax", "correctness", "Failed"),),  # contradicts the verified summary
])
def test_verified_status_without_consistent_log_fails_closed(stubs, methods):
    stubs.run = MethodLogOutcome(VERIFIED, methods)
    result = evaluate_candidate(SOURCE, frozen_contract=FROZEN)
    assert result.verdict is CandidateVerdict.UNKNOWN
    assert result.feedback == candidate.UNKNOWN_FEEDBACK


def test_target_is_the_frozen_method_name(stubs):
    stubs.run = MethodLogOutcome(VERIFIED, (MethodResult("Other", "correctness", "Passed"),))
    frozen = FrozenSpecification("Other", "method Other()", (), (), "0" * 64)
    assert evaluate_candidate(SOURCE, frozen_contract=frozen).verdict is CandidateVerdict.VERIFIED


def test_no_single_method_without_a_contract_has_no_obligations(stubs):
    source = SOURCE + "\nmethod Second() { }\n"
    result = evaluate_candidate(source, frozen_contract=None)
    assert result.verdict is CandidateVerdict.NO_OBLIGATIONS and result.target_method is None
    assert result.feedback == candidate.NO_TARGET_FEEDBACK


def test_unencodable_source_never_reaches_dafny(stubs):
    result = evaluate_candidate("method M() { } // \ud800", frozen_contract=None)
    assert result.verdict is CandidateVerdict.SYNTAX_ERROR and result.outcome is None
    assert stubs.calls == ["integrity"]


def test_invalid_timeout_is_rejected_before_any_check(stubs):
    with pytest.raises(ValueError):
        evaluate_candidate(SOURCE, frozen_contract=None, timeout=0)
    assert stubs.calls == []


def test_feedback_is_bounded(stubs):
    stubs.integrity = IntegrityCheck(False, tuple(f"assume statement at {n}:1" for n in range(500)))
    result = evaluate_candidate(SOURCE, frozen_contract=None)
    assert len(result.feedback.encode()) <= 2500


@pytest.mark.parametrize(("source", "expected"), [
    (SOURCE, "ArrayMax"),
    ("// method Fake()\nmethod Real() { var s := \"method Str\"; }\n", "Real"),
    ("function F(): int { 1 }\nmethod M() { }\n", "M"),
    ("method A() { }\nmethod B() { }\n", None),
    ("function F(): int { 1 }\n", None),
    ("method M() { /* unterminated", None),
])
def test_find_target_method(source, expected):
    assert find_target_method(source) == expected


# --- check_contract_vacuity -------------------------------------------------------------------

def test_contract_probe_replaces_the_body_with_assert_false():
    frozen = FrozenSpecification(
        "M", "method M(x: int) returns (r: int)",
        (("requires", "requires Pos(x)"), ("ensures", "ensures r == 0")),
        (("Pos", "predicate Pos(x: int) { x > 0 }"),), "0" * 64,
    )
    assert contract_probe(frozen) == (
        "predicate Pos(x: int) { x > 0 }\n\n"
        "method M(x: int) returns (r: int)\n  requires Pos(x)\n  ensures r == 0\n{\n  assert false;\n}\n"
    )


@pytest.mark.parametrize(("outcome", "rows", "status"), [
    (VERIFIED, (MethodResult("ArrayMax", "correctness", "Passed"),), VacuityStatus.VACUOUS),
    (FAILED, (MethodResult("ArrayMax", "correctness", "Failed"),), VacuityStatus.NOT_VACUOUS),
    # A helper failed but the probe itself verified: still vacuous.
    (FAILED, (MethodResult("ArrayMax", "correctness", "Passed"),
              MethodResult("Pos", "well-formedness", "Failed")), VacuityStatus.VACUOUS),
    (VERIFIED, (MethodResult("ArrayMax", "correctness", "Failed"),), VacuityStatus.UNAVAILABLE),
    (VERIFIED, (), VacuityStatus.UNAVAILABLE),
    (FAILED, None, VacuityStatus.UNAVAILABLE),
    (RESOLUTION, (), VacuityStatus.UNAVAILABLE),
    (TIMEOUT, None, VacuityStatus.UNAVAILABLE),
    (TOOL, None, VacuityStatus.UNAVAILABLE),
])
def test_vacuity_verdicts(stubs, outcome, rows, status):
    stubs.run = MethodLogOutcome(outcome, rows)
    result = check_contract_vacuity(FROZEN, SOURCE, timeout=5)
    assert result.status is status and result.ok is (status is VacuityStatus.NOT_VACUOUS)
    assert result.outcome is outcome
    name, data, _, timeout = stubs.verified_files[0]
    assert name == "candidate.dfy" and data == contract_probe(FROZEN).encode() and timeout == 5
    _no_leak(result.reason)


def test_vacuity_needs_the_contract_to_come_from_the_source(stubs):
    result = check_contract_vacuity(FROZEN, "method Other() { }\n")
    assert result.status is VacuityStatus.UNAVAILABLE and not result.ok
    assert stubs.calls == []


@pytest.mark.parametrize("source", [
    "method M() { /* unterminated\n",
    'method M() { var s := "unterminated; }\n',
    "method M() { if true {\n",
    "method M() { } }\n",
])
@pytest.mark.parametrize("preserve", [None, "method M() returns (r: int) { r := 1; }\n"])
def test_malformed_sources_fail_integrity_with_the_real_bodies(source, preserve):
    result = evaluate_candidate(source, frozen_contract=None, preserve_executable_of=preserve)
    assert result.verdict is CandidateVerdict.INTEGRITY_VIOLATION and result.outcome is None
    assert result.feedback.startswith(candidate.INTEGRITY_FEEDBACK)
    _no_leak(result.feedback)
