"""Translator shape check, candidate evaluation and contract adequacy against Dafny 4.11 (06.2)."""

import json
import shutil
from pathlib import Path

import pytest

from dafny_agents.agents.base import AgentStatus
from dafny_agents.agents.candidate import CandidateVerdict, check_contract_vacuity, evaluate_candidate
from dafny_agents.agents.messages import AgentInput
from dafny_agents.agents.translator import (
    LAYOUT_FEEDBACK,
    NO_METHOD_FEEDBACK,
    TranslatorAgent,
    check_translation,
    check_translation_shape,
)
from dafny_agents.evaluation import contract_adequacy
from dafny_agents.evaluation.contract_adequacy import (
    AdequacyProperty,
    AdequacyVerdict,
    PropertyStatus,
    check_contract_adequacy,
)
from dafny_agents.llm.testing import FakeProvider

pytestmark = [
    pytest.mark.dafny_integration,
    pytest.mark.skipif(shutil.which("dafny") is None, reason="Dafny is not on PATH"),
]
BENCHMARKS = Path(__file__).resolve().parents[2] / "benchmarks"


def _read(benchmark, name):
    return (BENCHMARKS / benchmark / name).read_text(encoding="utf-8")


def _signature(benchmark):
    return _read(benchmark, "signature.dfy").strip()


def _body(benchmark):
    source = _read(benchmark, "verified.dfy")
    return source[source.index("\n{\n") + 1:]


def _program(benchmark, *clauses, helpers=""):
    header = "\n".join([_signature(benchmark), *(f"  {clause}" for clause in clauses)])
    return f"{helpers}{header}\n{_body(benchmark)}"


def _assert_model_safe(text):
    for fragment in ("/", "\\", "dafny-", "source.dfy", "benchmarks", "verified"):
        assert fragment not in text, fragment


# Shape check with the real freeze (plan test 2) ----------------------------------------------------

MAX = "max_integer"


def test_correct_program_passes_the_shape_check():
    assert check_translation_shape(_read(MAX, "verified.dfy"), _signature(MAX)) == []


@pytest.mark.parametrize("program", [
    _read(MAX, "verified.dfy").replace("method MaxInteger", "method Maximum"),
    _read(MAX, "verified.dfy").replace("second: int", "second: nat"),
])
def test_changed_signature_fails(program):
    problems = check_translation_shape(program, _signature(MAX))
    assert len(problems) == 1 and problems[0].startswith("The method header differs")


def test_two_methods_fail():
    program = _read(MAX, "verified.dfy") + "\nmethod Twice(x: int) returns (y: int)\n{\n  y := 2 * x;\n}\n"
    problems = check_translation_shape(program, _signature(MAX))
    assert len(problems) == 1 and "2 methods" in problems[0]


def test_class_wrapper_fails():
    program = "class Box {\n" + _read(MAX, "verified.dfy") + "}\n"
    assert check_translation_shape(program, _signature(MAX)) == [NO_METHOD_FEEDBACK]


def test_helper_function_with_body_passes():
    helpers = "function Larger(a: int, b: int): int\n{\n  if a >= b then a else b\n}\n\n"
    program = _program(MAX, "ensures larger == Larger(first, second)", helpers=helpers)
    check = check_translation(program, _signature(MAX))
    assert check.ok, check.problems
    assert [name for name, _ in check.frozen.dependencies] == ["Larger"]


@pytest.mark.parametrize("extra", [
    "lemma Helper()\n  ensures true\n{\n}\n\n",  # outside the 05.1 layout
    "function Broken(x: int): int\n{\n  undefined_name\n}\n\n",  # does not resolve
])
def test_layout_or_resolution_failure_gets_the_fixed_message(extra):
    check = check_translation(extra + _read(MAX, "verified.dfy"), _signature(MAX))
    assert check.problems == (LAYOUT_FEEDBACK,) and check.frozen is None
    assert check.specification_error
    _assert_model_safe(check.feedback)


# Hand-written "model outputs" through the Translator, the shape check and evaluate_candidate --------

GOOD = _program(MAX, "ensures larger == if first >= second then first else second")
WEAK = _program(MAX, "ensures larger >= first")
WRONG_SIGNATURE = GOOD.replace("returns (larger: int)", "returns (result: int)").replace(
    "larger :=", "result :=")
ASSUME = GOOD.replace("  if first >= second {", "  assume first != second;\n  if first >= second {")


def _translate(program):
    reply = json.dumps({"program": program, "assumptions": []})
    task = AgentInput(requirements=_read(MAX, "requirements.md"), signature=_signature(MAX),
                      candidate_source=None, frozen_contract=None)
    result = TranslatorAgent(FakeProvider([reply])).propose(task)
    assert result.status is AgentStatus.PROPOSED, result.error
    return result.response.program


def test_good_translation_verifies_is_not_vacuous_and_is_adequate():
    program = _translate(GOOD)
    check = check_translation(program, _signature(MAX))
    assert check.ok, check.problems
    evaluation = evaluate_candidate(program, frozen_contract=None)
    assert evaluation.verdict is CandidateVerdict.VERIFIED and evaluation.target_method == "MaxInteger"
    assert check_contract_vacuity(check.frozen, program).ok
    report = check_contract_adequacy(_read(MAX, "verified.dfy"), program, transplant=False)
    assert report.verdict is AdequacyVerdict.ADEQUATE, report.reason


def test_weak_translation_verifies_but_is_not_adequate_and_transplants_miss_it():
    program = _translate(WEAK)
    check = check_translation(program, _signature(MAX))
    assert check.ok
    assert evaluate_candidate(program, frozen_contract=None).verdict is CandidateVerdict.VERIFIED
    report = check_contract_adequacy(_read(MAX, "verified.dfy"), program,
                                     buggy_source=_read(MAX, "buggy.dfy"))
    assert report.verdict is AdequacyVerdict.INADEQUATE
    assert report.failed == (AdequacyProperty.NOT_TOO_WEAK,)
    # The transplant check alone would have called this contract adequate.
    assert report.transplant.reference_body_verified is True
    assert report.transplant.buggy_body_verified is False


def test_wrong_signature_is_rejected_before_dafny():
    check = check_translation(_translate(WRONG_SIGNATURE), _signature(MAX))
    assert not check.ok and check.frozen is None
    assert check.problems[0].startswith("The method header differs")


def test_assume_is_rejected_by_the_integrity_check():
    program = _translate(ASSUME)
    check = check_translation(program, _signature(MAX))
    assert not check.ok and "assume statement" in check.feedback
    assert evaluate_candidate(program, frozen_contract=None).verdict is CandidateVerdict.INTEGRITY_VIOLATION


# Contract adequacy on all three benchmarks (plan test 3) -------------------------------------------

REQUIRES = {
    "max_integer": [],
    "array_max": ["requires values.Length > 0"],
    "linear_search": [],
}
CASES = {
    "max_integer": {
        "weak": ["ensures larger >= first"],
        "domain": ["requires first > second", "ensures larger >= first", "ensures larger >= second",
                   "ensures larger == first || larger == second"],
        "strong": ["ensures larger >= first", "ensures larger >= second",
                   "ensures larger == first || larger == second", "ensures larger >= 0"],
        "old": ["ensures larger >= first", "ensures larger >= second",
                "ensures larger == old(first) || larger == old(second)"],
    },
    "array_max": {
        "weak": ["requires values.Length > 0",
                 "ensures forall index :: 0 <= index < values.Length ==> values[index] <= maximum"],
        "domain": ["requires values.Length > 1",
                   "ensures exists index :: 0 <= index < values.Length && values[index] == maximum",
                   "ensures forall index :: 0 <= index < values.Length ==> values[index] <= maximum"],
        "strong": ["requires values.Length > 0", "ensures maximum > 0"],
        "old": ["requires values.Length > 0",
                "ensures exists index :: 0 <= index < values.Length && values[index] == maximum",
                "ensures forall index :: 0 <= index < values.Length ==> values[index] <= maximum",
                "ensures values[..] == old(values[..])"],
    },
    "linear_search": {
        "weak": ["ensures index != -1 ==> 0 <= index < values.Length && values[index] == target"],
        "domain": ["requires values.Length > 0",
                   "ensures index != -1 ==> 0 <= index < values.Length && values[index] == target",
                   "ensures index == -1 ==> forall p :: 0 <= p < values.Length ==> values[p] != target"],
        "strong": ["ensures index != -1 ==> 0 <= index < values.Length && values[index] == target",
                   "ensures index == -1 ==> forall p :: 0 <= p < values.Length ==> values[p] != target",
                   "ensures index != -1 ==> forall p :: 0 <= p < index ==> values[p] != target"],
        "old": ["ensures index != -1 ==> 0 <= index < values.Length && values[index] == target",
                "ensures index == -1 ==> forall p :: 0 <= p < values.Length ==> values[p] != target",
                "ensures values[..] == old(values[..])"],
    },
}
BENCHMARK_IDS = sorted(CASES)


def _adequacy(benchmark, program, **kwargs):
    kwargs.setdefault("transplant", False)
    return check_contract_adequacy(_read(benchmark, "verified.dfy"), program, **kwargs)


@pytest.mark.parametrize("benchmark", BENCHMARK_IDS)
def test_reference_contract_is_adequate(benchmark):
    report = _adequacy(benchmark, _read(benchmark, "verified.dfy"))
    assert report.verdict is AdequacyVerdict.ADEQUATE, report.reason
    assert report.reference_sha256 == report.candidate_sha256


@pytest.mark.parametrize("benchmark", BENCHMARK_IDS)
def test_ensures_true_is_too_weak(benchmark):
    report = _adequacy(benchmark, _program(benchmark, *REQUIRES[benchmark], "ensures true"))
    assert report.verdict is AdequacyVerdict.INADEQUATE
    assert report.failed == (AdequacyProperty.NOT_TOO_WEAK,)


@pytest.mark.parametrize("benchmark", BENCHMARK_IDS)
def test_weakened_contract_is_too_weak(benchmark):
    report = _adequacy(benchmark, _program(benchmark, *CASES[benchmark]["weak"]))
    assert report.verdict is AdequacyVerdict.INADEQUATE
    assert report.failed == (AdequacyProperty.NOT_TOO_WEAK,)


@pytest.mark.parametrize("benchmark", BENCHMARK_IDS)
def test_extra_requires_does_not_cover_the_domain(benchmark):
    report = _adequacy(benchmark, _program(benchmark, *CASES[benchmark]["domain"]))
    assert report.verdict is AdequacyVerdict.INADEQUATE
    assert report.failed == (AdequacyProperty.DOMAIN_COVERED,)


@pytest.mark.parametrize("benchmark", BENCHMARK_IDS)
def test_over_strong_contract_is_too_strong(benchmark):
    report = _adequacy(benchmark, _program(benchmark, *CASES[benchmark]["strong"]))
    assert report.verdict is AdequacyVerdict.INADEQUATE
    assert AdequacyProperty.NOT_TOO_STRONG in report.failed
    assert report.status(AdequacyProperty.DOMAIN_COVERED) is PropertyStatus.HOLDS


@pytest.mark.parametrize("benchmark", BENCHMARK_IDS)
def test_old_clause_is_inconclusive(benchmark):
    # On max_integer, `old` of a plain int is a Dafny warning, so the freeze itself fails;
    # on the array benchmarks the contract freezes and the two-state gate applies.
    report = _adequacy(benchmark, _program(benchmark, *CASES[benchmark]["old"]))
    assert report.verdict is AdequacyVerdict.INCONCLUSIVE, report.reason
    assert report.failed == ()


@pytest.mark.parametrize("benchmark", BENCHMARK_IDS)
def test_injected_resolver_failure_is_inconclusive(benchmark, monkeypatch):
    original = contract_adequacy.lemma_source

    def broken(*args):
        return original(*args) + "\nlemma Injected()\n  ensures undefined_name\n{\n}\n"

    monkeypatch.setattr(contract_adequacy, "lemma_source", broken)
    report = _adequacy(benchmark, _read(benchmark, "verified.dfy"))
    assert report.verdict is AdequacyVerdict.INCONCLUSIVE and report.failed == ()
    statuses = [item.outcome.status.value for item in report.properties if item.outcome is not None]
    assert statuses and set(statuses) == {"RESOLUTION_ERROR"}


def test_equivalent_contract_with_a_helper_predicate_is_adequate():
    helpers = ("predicate IsUpperBound(a: array<int>, m: int)\n  reads a\n{\n"
               "  forall k :: 0 <= k < a.Length ==> a[k] <= m\n}\n\n")
    program = _program("array_max", "requires 0 < values.Length", "ensures IsUpperBound(values, maximum)",
                       "ensures exists k :: 0 <= k < values.Length && values[k] == maximum", helpers=helpers)
    report = _adequacy("array_max", program, buggy_source=_read("array_max", "buggy.dfy"), transplant=True)
    assert report.verdict is AdequacyVerdict.ADEQUATE, report.reason
    assert report.transplant.reference_body_verified is True
    assert report.transplant.buggy_body_verified is False
