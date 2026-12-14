"""Contract adequacy (06.2): the pure parts, with Dafny stubbed out."""

import re
from pathlib import Path

import pytest

from dafny_agents.evaluation import contract_adequacy as adequacy
from dafny_agents.evaluation.contract_adequacy import (
    DOMAIN_LEMMA,
    MODIFIES_REASON,
    STRONG_LEMMA,
    TWO_STATE_REASON,
    WEAK_LEMMA,
    AdequacyProperty,
    AdequacyVerdict,
    ComparisonUnavailable,
    LemmaResult,
    PropertyStatus,
    TransplantEvidence,
    adequacy_lemmas,
    check_contract_adequacy,
    classify_lemma_run,
    compare_contracts,
    method_body,
    prepare_comparison,
    rename_identifiers,
    transplant_source,
)
from dafny_agents.safeguards.specification import FrozenSpecification, SpecificationError
from dafny_agents.verification.dafny_runner import VerificationResult
from dafny_agents.verification.diagnostics import Diagnostic, VerificationOutcome, VerificationStatus
from dafny_agents.verification.method_log import MethodLogOutcome, MethodResult

SIGNATURE = "method ArrayMax(values: array<int>) returns (maximum: int)"
HELPER = (
    "predicate Bound(a: array<int>, m: int)\n  reads a\n{\n  forall k :: 0 <= k < a.Length ==> a[k] <= m\n}"
)
REFERENCE = FrozenSpecification(
    "ArrayMax", SIGNATURE,
    (("requires", "requires values.Length > 0"),
     ("ensures", "ensures exists i :: 0 <= i < values.Length && values[i] == maximum"),
     ("ensures", "ensures Bound(values, maximum)")),
    (("Bound", HELPER),), "r" * 64,
)
CANDIDATE = FrozenSpecification(
    "ArrayMax", SIGNATURE,
    (("requires", "requires 0 < values.Length // nonempty"),
     ("ensures", "ensures Bound(values, maximum)")),
    (("Bound", HELPER),), "c" * 64,
)


def _replace(frozen, **changes):
    fields = dict(method_name=frozen.method_name, signature=frozen.signature, clauses=frozen.clauses,
                  dependencies=frozen.dependencies, sha256=frozen.sha256)
    fields.update(changes)
    return FrozenSpecification(**fields)


class Runner:
    """A stub lemma runner: a fixed status per lemma name, HOLDS otherwise."""

    def __init__(self, **statuses):
        self.statuses = statuses
        self.calls = []

    def __call__(self, source, lemma, timeout):
        self.calls.append((lemma, source, timeout))
        return LemmaResult(self.statuses.get(lemma, PropertyStatus.HOLDS), "stub", None)


def _run(status, methods, diagnostics=()):
    outcome = VerificationOutcome(status, VerificationResult(4, 0.1), tuple(diagnostics), None, None)
    return MethodLogOutcome(outcome, methods)


def _diagnostic(category):
    return Diagnostic("message", category, "Verifier", "adequacy.dfy", 3, 0)


# Preparation -------------------------------------------------------------------------------------


def test_helpers_are_renamed_apart_and_members_are_kept():
    comparison = prepare_comparison(REFERENCE, CANDIDATE)
    assert comparison.reference_names == {"Bound": "Ref_Bound"}
    assert comparison.reference.helpers[0].startswith("predicate Ref_Bound(a: array<int>, m: int)")
    assert comparison.candidate.helpers[0].startswith("predicate Cand_Bound(")
    assert "a.Length" in comparison.candidate.helpers[0]
    assert comparison.reference.ensures[1] == "Ref_Bound(values, maximum)"
    assert comparison.candidate.ensures == ("Cand_Bound(values, maximum)",)
    assert comparison.candidate.requires == ("0 < values.Length // nonempty",)
    assert comparison.parameters == "values: array<int>, maximum: int"
    assert comparison.inputs == "values: array<int>"


def test_fresh_names_avoid_existing_identifiers():
    candidate = _replace(CANDIDATE, clauses=(("ensures", "ensures Ref_Bound(values, maximum)"),),
                         dependencies=(("Ref_Bound", HELPER.replace("Bound", "Ref_Bound")),))
    comparison = prepare_comparison(REFERENCE, candidate)
    assert comparison.reference_names == {"Bound": "Ref_1_Bound"}
    assert comparison.candidate.ensures == ("Cand_Ref_Bound(values, maximum)",)


def test_rename_skips_member_names_comments_and_literals():
    text = 'f(x) + s.f + g(f, "f") // f\n'
    assert rename_identifiers(text, {"f": "Ref_f"}) == 'Ref_f(x) + s.f + g(Ref_f, "f") // f\n'


def test_lemmas_follow_the_plan_with_clauses_in_order():
    lemmas = adequacy_lemmas(prepare_comparison(REFERENCE, CANDIDATE))
    name, source = lemmas[AdequacyProperty.DOMAIN_COVERED]
    assert name == DOMAIN_LEMMA
    assert "lemma Adequacy_DomainCovered(values: array<int>)\n" in source
    assert "  requires values.Length > 0\n  ensures 0 < values.Length // nonempty\n{\n}\n" in source

    name, source = lemmas[AdequacyProperty.NOT_TOO_WEAK]
    assert name == WEAK_LEMMA
    lemma = source[source.index("lemma "):]
    assert lemma.splitlines() == [
        "lemma Adequacy_NotTooWeak(values: array<int>, maximum: int)",
        "  requires values.Length > 0",
        "  requires 0 < values.Length // nonempty",
        "  requires Cand_Bound(values, maximum)",
        "  ensures exists i :: 0 <= i < values.Length && values[i] == maximum",
        "  ensures Ref_Bound(values, maximum)",
        "{",
        "}",
    ]
    assert source.startswith("predicate Ref_Bound(") and "predicate Cand_Bound(" in source

    name, source = lemmas[AdequacyProperty.NOT_TOO_STRONG]
    lemma = source[source.index("lemma "):]
    assert name == STRONG_LEMMA
    assert lemma.splitlines()[1:5] == [
        "  requires values.Length > 0",
        "  requires 0 < values.Length // nonempty",
        "  requires exists i :: 0 <= i < values.Length && values[i] == maximum",
        "  requires Ref_Bound(values, maximum)",
    ]
    assert lemma.splitlines()[5] == "  ensures Cand_Bound(values, maximum)"


def test_empty_conclusion_needs_no_lemma():
    candidate = _replace(CANDIDATE, clauses=(), dependencies=())
    lemmas = adequacy_lemmas(prepare_comparison(REFERENCE, candidate))
    assert lemmas[AdequacyProperty.DOMAIN_COVERED] is None
    assert lemmas[AdequacyProperty.NOT_TOO_STRONG] is None
    assert lemmas[AdequacyProperty.NOT_TOO_WEAK] is not None


@pytest.mark.parametrize("signature", [
    "method ArrayMax(values: array<int>) returns (largest: int)",
    "method ArrayMax(values: seq<int>) returns (maximum: int)",
])
def test_different_signature_is_unavailable(signature):
    with pytest.raises(ComparisonUnavailable, match="differs"):
        prepare_comparison(REFERENCE, _replace(CANDIDATE, signature=signature))


def test_type_parameters_are_unavailable():
    signature = "method Find<T>(values: seq<T>) returns (index: int)"
    with pytest.raises(ComparisonUnavailable):
        prepare_comparison(_replace(REFERENCE, signature=signature), _replace(CANDIDATE, signature=signature))


def test_method_without_results_has_only_parameters():
    signature = "method Check(n: int)"
    comparison = prepare_comparison(_replace(REFERENCE, signature=signature, clauses=(), dependencies=()),
                                    _replace(CANDIDATE, signature=signature, clauses=(), dependencies=()))
    assert comparison.parameters == comparison.inputs == "n: int"


# The comparison ----------------------------------------------------------------------------------


def test_all_lemmas_hold_is_adequate():
    runner = Runner()
    report = compare_contracts(REFERENCE, CANDIDATE, runner=runner, timeout=7)
    assert report.verdict is AdequacyVerdict.ADEQUATE and report.adequate
    assert [item.property for item in report.properties] == list(AdequacyProperty)
    assert {name for name, _, _ in runner.calls} == {DOMAIN_LEMMA, WEAK_LEMMA, STRONG_LEMMA}
    assert {timeout for _, _, timeout in runner.calls} == {7}
    assert report.reference_sha256 == "r" * 64 and report.candidate_sha256 == "c" * 64
    assert report.transplant is None


@pytest.mark.parametrize(("lemma", "prop"), [
    (DOMAIN_LEMMA, AdequacyProperty.DOMAIN_COVERED),
    (WEAK_LEMMA, AdequacyProperty.NOT_TOO_WEAK),
    (STRONG_LEMMA, AdequacyProperty.NOT_TOO_STRONG),
])
def test_one_refuted_lemma_is_inadequate(lemma, prop):
    report = compare_contracts(REFERENCE, CANDIDATE, runner=Runner(**{lemma: PropertyStatus.FAILS}))
    assert report.verdict is AdequacyVerdict.INADEQUATE and report.failed == (prop,)
    assert report.status(prop) is PropertyStatus.FAILS
    assert prop.value in report.reason


def test_undecided_lemma_is_inconclusive_never_adequate_or_failed():
    report = compare_contracts(REFERENCE, CANDIDATE,
                               runner=Runner(**{WEAK_LEMMA: PropertyStatus.INCONCLUSIVE}))
    assert report.verdict is AdequacyVerdict.INCONCLUSIVE and report.failed == ()
    assert report.status(AdequacyProperty.NOT_TOO_WEAK) is PropertyStatus.INCONCLUSIVE


def test_a_failure_outweighs_an_undecided_lemma():
    runner = Runner(**{WEAK_LEMMA: PropertyStatus.INCONCLUSIVE, STRONG_LEMMA: PropertyStatus.FAILS})
    report = compare_contracts(REFERENCE, CANDIDATE, runner=runner)
    assert report.verdict is AdequacyVerdict.INADEQUATE
    assert report.failed == (AdequacyProperty.NOT_TOO_STRONG,)


@pytest.mark.parametrize("clause", ["ensures values[..] == old(values[..])", "ensures unchanged(values)",
                                    "ensures fresh(values)"])
def test_two_state_contract_is_inconclusive_without_running_dafny(clause):
    candidate = _replace(CANDIDATE, clauses=CANDIDATE.clauses + (("ensures", clause),))
    runner = Runner()
    report = compare_contracts(REFERENCE, candidate, runner=runner)
    assert report.verdict is AdequacyVerdict.INCONCLUSIVE and runner.calls == []
    assert TWO_STATE_REASON in report.reason
    assert report.status(AdequacyProperty.FRAME) is PropertyStatus.HOLDS


def test_two_state_helper_is_inconclusive():
    helper = "twostate predicate Same(a: array<int>)\n{\n  a[..] == old(a[..])\n}"
    candidate = _replace(CANDIDATE, dependencies=CANDIDATE.dependencies + (("Same", helper),))
    assert compare_contracts(REFERENCE, candidate, runner=Runner()).verdict is AdequacyVerdict.INCONCLUSIVE


def test_extra_modifies_fails_the_frame_without_lemmas():
    candidate = _replace(CANDIDATE, clauses=CANDIDATE.clauses + (("modifies", "modifies values"),))
    runner = Runner()
    report = compare_contracts(REFERENCE, candidate, runner=runner)
    assert report.verdict is AdequacyVerdict.INADEQUATE
    assert report.failed == (AdequacyProperty.FRAME,) and runner.calls == []
    assert MODIFIES_REASON in report.reason


def test_frame_subset_holds_syntactically():
    reference = _replace(REFERENCE, clauses=REFERENCE.clauses + (("modifies", "modifies values, other"),))
    candidate = _replace(CANDIDATE, clauses=CANDIDATE.clauses + (("modifies", "modifies other"),))
    report = compare_contracts(reference, candidate, runner=Runner())
    assert report.status(AdequacyProperty.FRAME) is PropertyStatus.HOLDS
    assert report.verdict is AdequacyVerdict.INCONCLUSIVE  # modifies: lemmas out of scope


def test_signature_mismatch_report_is_inconclusive():
    report = compare_contracts(REFERENCE, _replace(CANDIDATE, signature=SIGNATURE.replace("maximum", "m")),
                               runner=Runner())
    assert report.verdict is AdequacyVerdict.INCONCLUSIVE
    assert all(item.status is PropertyStatus.INCONCLUSIVE for item in report.properties)


def test_bad_timeout_is_rejected():
    with pytest.raises(ValueError):
        compare_contracts(REFERENCE, CANDIDATE, runner=Runner(), timeout=0)


# Reading a lemma run -----------------------------------------------------------------------------


def test_verified_lemma_holds():
    run = _run(VerificationStatus.VERIFIED, (MethodResult(WEAK_LEMMA, "correctness", "Passed"),))
    assert classify_lemma_run(run, WEAK_LEMMA).status is PropertyStatus.HOLDS


def test_verified_without_a_correctness_row_is_inconclusive():
    run = _run(VerificationStatus.VERIFIED, ())
    assert classify_lemma_run(run, WEAK_LEMMA).status is PropertyStatus.INCONCLUSIVE


def test_only_the_lemma_postcondition_failing_is_a_failure():
    run = _run(VerificationStatus.VERIFICATION_FAILED,
               (MethodResult(WEAK_LEMMA, "correctness", "Failed"),
                MethodResult("Ref_Bound", "well-formedness", "Passed")),
               [_diagnostic("postcondition")])
    result = classify_lemma_run(run, WEAK_LEMMA)
    assert result.status is PropertyStatus.FAILS and result.outcome is run.outcome


@pytest.mark.parametrize(("rows", "categories"), [
    ((MethodResult(WEAK_LEMMA, "well-formedness", "Failed"),
      MethodResult(WEAK_LEMMA, "correctness", "Failed")), ["bounds", "postcondition"]),
    ((MethodResult(WEAK_LEMMA, "correctness", "Failed"), MethodResult("Cand_F", "well-formedness", "Failed")),
     ["postcondition"]),
    ((MethodResult(WEAK_LEMMA, "correctness", "Failed"),), ["precondition"]),
    ((MethodResult(WEAK_LEMMA, "correctness", "Failed"),), []),
    (None, ["postcondition"]),
])
def test_other_failures_are_inconclusive(rows, categories):
    run = _run(VerificationStatus.VERIFICATION_FAILED, rows, [_diagnostic(kind) for kind in categories])
    assert classify_lemma_run(run, WEAK_LEMMA).status is PropertyStatus.INCONCLUSIVE


@pytest.mark.parametrize("status", [VerificationStatus.RESOLUTION_ERROR, VerificationStatus.SYNTAX_ERROR,
                                    VerificationStatus.TIMEOUT, VerificationStatus.TOOL_ERROR,
                                    VerificationStatus.UNKNOWN])
def test_tool_problems_are_inconclusive(status):
    run = _run(status, None, [_diagnostic("resolution")])
    result = classify_lemma_run(run, WEAK_LEMMA)
    assert result.status is PropertyStatus.INCONCLUSIVE and status.value in result.reason


def test_run_lemma_writes_the_scratch_file_and_classifies(monkeypatch):
    seen = []

    def fake_verify(path, *, timeout):
        seen.append((Path(path).name, Path(path).read_text(encoding="utf-8"), timeout))
        return _run(VerificationStatus.VERIFIED, (MethodResult("L", "correctness", "Passed"),))

    monkeypatch.setattr(adequacy, "verify_with_method_log", fake_verify)
    assert adequacy.run_lemma("lemma L() ensures true {}\n", "L", 5).status is PropertyStatus.HOLDS
    assert seen == [("adequacy.dfy", "lemma L() ensures true {}\n", 5)]


# Freezing and transplants ------------------------------------------------------------------------

PROGRAM = """\
method MaxInteger(first: int, second: int) returns (larger: int)
  ensures larger >= first
{
  if first >= second {
    larger := first;
  } else {
    larger := second;
  }
}
"""


def test_method_body_and_transplant_source():
    body = method_body(PROGRAM)
    assert body.startswith("{\n  if first >= second") and body.endswith("}")
    frozen = FrozenSpecification("MaxInteger", PROGRAM.splitlines()[0],
                                 (("ensures", "ensures larger >= first"),), (), "x" * 64)
    source = transplant_source(prepare_comparison(frozen, frozen), body)
    assert source == PROGRAM


def test_method_body_rejects_unsupported_layout():
    with pytest.raises(SpecificationError):
        method_body("class C { }")


def test_freeze_failure_is_inconclusive_with_the_raw_error(monkeypatch):
    def fake_freeze(source):
        if "bad" in source:
            raise SpecificationError("Dafny could not resolve the source: /tmp/x/source.dfy")
        return REFERENCE

    monkeypatch.setattr(adequacy, "freeze_specification", fake_freeze)
    runner = Runner()
    report = check_contract_adequacy("good", "bad", runner=runner)
    assert report.verdict is AdequacyVerdict.INCONCLUSIVE and runner.calls == []
    assert report.reference_sha256 == "r" * 64 and report.candidate_sha256 is None
    assert "translated" in report.reason and "/tmp/x" in report.error

    report = check_contract_adequacy("bad", "good", runner=runner)
    assert "reference" in report.reason and report.reference_sha256 is None


@pytest.mark.parametrize("evidence", [TransplantEvidence(True, False), TransplantEvidence(False, True),
                                      TransplantEvidence(None, None)])
def test_transplant_evidence_never_changes_the_verdict(monkeypatch, evidence):
    frozen = {"reference": REFERENCE, "candidate": CANDIDATE}
    monkeypatch.setattr(adequacy, "freeze_specification", lambda source: frozen[source])
    monkeypatch.setattr(adequacy, "transplant_evidence", lambda *args, **kwargs: evidence)
    for statuses, verdict in (({}, AdequacyVerdict.ADEQUATE),
                              ({WEAK_LEMMA: PropertyStatus.FAILS}, AdequacyVerdict.INADEQUATE)):
        report = check_contract_adequacy("reference", "candidate", buggy_source="buggy",
                                         runner=Runner(**statuses))
        assert report.verdict is verdict and report.transplant == evidence
        without = check_contract_adequacy("reference", "candidate", transplant=False,
                                          runner=Runner(**statuses))
        assert without.transplant is None and without.verdict is verdict


def test_agents_package_never_imports_the_evaluator():
    agents = Path(adequacy.__file__).resolve().parents[1] / "agents"
    imports = re.compile(r"^\s*(?:from|import)\s+[\w.]*(?:evaluation|contract_adequacy)", re.MULTILINE)
    paths = list(agents.glob("*.py"))
    assert any(path.name == "translator.py" for path in paths)
    for path in paths:
        assert not imports.search(path.read_text(encoding="utf-8")), path.name
