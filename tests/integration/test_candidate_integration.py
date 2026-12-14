"""Candidate evaluation and the vacuity probe against Dafny 4.11 and the benchmark variants."""

import shutil
from pathlib import Path

import pytest

from dafny_agents.agents import candidate
from dafny_agents.agents.candidate import (
    CandidateVerdict,
    VacuityStatus,
    check_contract_vacuity,
    evaluate_candidate,
)
from dafny_agents.safeguards.specification import freeze_specification

pytestmark = [
    pytest.mark.dafny_integration,
    pytest.mark.skipif(shutil.which("dafny") is None, reason="Dafny is not on PATH"),
]
BENCHMARKS = Path(__file__).resolve().parents[2] / "benchmarks"
EMPTY_METHOD_WITH_HELPER = """\
function Half(x: int): int
  requires x > 0
{
  10 / x
}

method M() { }
"""
VACUOUS = """\
method M() returns (r: int)
  requires false
  ensures r == 0
{
  r := 7;
}
"""


def _read(benchmark, variant):
    return (BENCHMARKS / benchmark / f"{variant}.dfy").read_text(encoding="utf-8")


def _assert_model_safe(feedback):
    for fragment in ("/", "\\", "dafny-", "benchmarks", "verified.dfy", "incomplete.dfy", "source.dfy"):
        assert fragment not in feedback


@pytest.mark.parametrize("benchmark", ["max_integer", "array_max", "linear_search"])
def test_verified_benchmark_is_verified(benchmark):
    source = _read(benchmark, "verified")
    result = evaluate_candidate(source, frozen_contract=freeze_specification(source))
    assert result.verdict is CandidateVerdict.VERIFIED, result.feedback
    assert result.integrity.ok and result.specification.preserved


@pytest.mark.parametrize("benchmark", ["array_max", "linear_search"])
def test_incomplete_benchmark_fails_verification(benchmark):
    original = _read(benchmark, "verified")
    source = _read(benchmark, "incomplete")
    result = evaluate_candidate(
        source, frozen_contract=freeze_specification(original), preserve_executable_of=original,
    )
    assert result.verdict is CandidateVerdict.VERIFICATION_FAILED
    assert result.feedback.startswith("Dafny could not verify the program.\n1. candidate.dfy line ")
    _assert_model_safe(result.feedback)


def test_assume_false_is_rejected_before_dafny(monkeypatch):
    original = _read("array_max", "verified")
    frozen = freeze_specification(original)

    def refuse(*args, **kwargs):
        raise AssertionError("Dafny must not run after an integrity violation")

    monkeypatch.setattr(candidate, "check_specification", refuse)
    monkeypatch.setattr(candidate, "verify_with_method_log", refuse)
    source = original.replace("  maximum := values[0];", "  assume false;\n  maximum := values[0];")
    assert source != original
    result = evaluate_candidate(source, frozen_contract=frozen)
    assert result.verdict is CandidateVerdict.INTEGRITY_VIOLATION
    assert result.outcome is None and result.specification is None
    assert "assume" in result.feedback
    _assert_model_safe(result.feedback)


def test_weakened_ensures_changes_the_contract():
    original = _read("max_integer", "verified")
    source = original.replace("  ensures larger == first || larger == second\n", "")
    assert source != original
    result = evaluate_candidate(source, frozen_contract=freeze_specification(original))
    assert result.verdict is CandidateVerdict.CONTRACT_CHANGED
    assert "(ensures)" in result.feedback and result.outcome is None
    _assert_model_safe(result.feedback)


def test_resolver_failure_in_the_contract_check_is_unavailable_without_paths():
    original = _read("array_max", "verified")
    source = original.replace("maximum := values[0];", "maximum := values[0] + undefinedName;")
    assert source != original
    result = evaluate_candidate(source, frozen_contract=freeze_specification(original))
    assert result.verdict is CandidateVerdict.CONTRACT_CHECK_UNAVAILABLE
    assert result.specification.error and "undefinedName" in result.specification.error
    assert result.feedback == candidate.CONTRACT_UNAVAILABLE_FEEDBACK
    assert result.outcome is None
    _assert_model_safe(result.feedback)


@pytest.mark.parametrize("frozen", [False, True])
def test_empty_method_with_a_helper_has_no_obligations(frozen):
    contract = freeze_specification(EMPTY_METHOD_WITH_HELPER) if frozen else None
    result = evaluate_candidate(EMPTY_METHOD_WITH_HELPER, frozen_contract=contract)
    assert result.outcome.verified_count == 1  # the file summary says "1 verified"
    assert result.verdict is CandidateVerdict.NO_OBLIGATIONS
    assert result.target_method == "M"
    _assert_model_safe(result.feedback)


def test_requires_false_contract_is_vacuous_while_a_normal_contract_is_not():
    vacuous = check_contract_vacuity(freeze_specification(VACUOUS), VACUOUS)
    assert vacuous.status is VacuityStatus.VACUOUS and not vacuous.ok
    # Without the probe, the vacuous program itself would be accepted.
    assert evaluate_candidate(VACUOUS, frozen_contract=None).verdict is CandidateVerdict.VERIFIED

    for benchmark in ("max_integer", "array_max", "linear_search"):
        source = _read(benchmark, "verified")
        result = check_contract_vacuity(freeze_specification(source), source)
        assert result.status is VacuityStatus.NOT_VACUOUS and result.ok, benchmark
