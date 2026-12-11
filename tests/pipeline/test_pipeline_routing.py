"""Routing in the repair loop and translate mode (06.5 test 1), with stubbed Dafny and fuzzer."""

import pytest
from pipeline_testkit import (  # noqa: F401  (no_dafny is an autouse fixture)
    BUGGY,
    CONTRACT,
    FIXED,
    PROVED,
    SIGNATURE,
    WEAKENED,
    WRONG,
    Stubs,
    config,
    corrector_reply,
    evaluation,
    no_dafny,
    postcondition_failure,
    program,
    prover_reply,
    translator_reply,
)

from dafny_agents.agents.candidate import CandidateVerdict
from dafny_agents.agents.translator import TranslationCheck
from dafny_agents.llm.testing import FakeProvider
from dafny_agents.oracles import ORACLE_RULES
from dafny_agents.pipeline import (
    Budget,
    ContractApproval,
    PipelineStatus,
    read_steps,
    run_repair,
    run_translate,
)
from dafny_agents.safeguards.integrity import IntegrityCheck

APPROVED = (ContractApproval(CONTRACT.sha256, "tester", "2026-12-10T00:00:00+00:00", "approvals_file"),)


def agents(result):
    return [step["kind"] for step in read_steps(result.run_dir) if step["agent"]]


def user_message(provider, index):
    return provider.requests[index].messages[-1].content


def test_verification_failure_without_fuzz_goes_to_the_prover(tmp_path):
    stubs = Stubs({BUGGY: CandidateVerdict.VERIFICATION_FAILED, PROVED: CandidateVerdict.VERIFIED})
    provider = FakeProvider([prover_reply(PROVED)])
    result = run_repair(BUGGY, provider=provider, config=config(tmp_path), tools=stubs.tools())
    assert agents(result) == ["prove"]
    assert result.status is PipelineStatus.VERIFIED_UNREVIEWED_CONTRACT
    assert result.final_source == PROVED
    assert stubs.evaluations[-1] == (PROVED, CONTRACT, BUGGY)  # executable preserved for the Prover
    assert "Program to prove" in user_message(provider, 0)


def test_prover_exhausted_goes_to_the_corrector(tmp_path):
    first, second = program("r := x + 0;"), program("r := x - 0;")
    stubs = Stubs({first: CandidateVerdict.EXECUTABLE_CHANGED, second: CandidateVerdict.EXECUTABLE_CHANGED,
                   FIXED: CandidateVerdict.VERIFIED})
    provider = FakeProvider([prover_reply(first), prover_reply(second), corrector_reply(FIXED)])
    cfg = config(tmp_path, budget=Budget(prover_attempts=2))
    result = run_repair(BUGGY, provider=provider, config=cfg, tools=stubs.tools())
    assert agents(result) == ["prove", "prove", "correct"]
    assert result.status is PipelineStatus.VERIFIED_UNREVIEWED_CONTRACT
    assert result.diagnosis.value == "implementation_bug"
    assert stubs.evaluations[-1] == (FIXED, CONTRACT, None)  # the Corrector may change code


def test_same_postcondition_failure_after_one_prover_attempt_goes_to_the_corrector(tmp_path):
    stubs = Stubs({BUGGY: CandidateVerdict.VERIFICATION_FAILED, FIXED: CandidateVerdict.VERIFIED})
    provider = FakeProvider([prover_reply(BUGGY, "The code looks wrong."), corrector_reply(FIXED)])
    result = run_repair(BUGGY, provider=provider, config=config(tmp_path), tools=stubs.tools())
    assert agents(result) == ["prove", "correct"]
    steps = read_steps(result.run_dir)
    assert "escalate_to_corrector" in steps[1]["detail"]
    assert result.status is PipelineStatus.VERIFIED_UNREVIEWED_CONTRACT


def test_a_shifted_line_with_the_same_text_is_the_same_failure(tmp_path):
    moved = program("r := 0;\n  assert true;")
    stubs = Stubs({
        BUGGY: evaluation(CandidateVerdict.VERIFICATION_FAILED, BUGGY,
                          diagnostics=(postcondition_failure(5),)),
        moved: evaluation(CandidateVerdict.VERIFICATION_FAILED, moved,
                          diagnostics=(postcondition_failure(6),)),
        FIXED: CandidateVerdict.VERIFIED,
    })
    provider = FakeProvider([prover_reply(moved), corrector_reply(FIXED)])
    result = run_repair(BUGGY, provider=provider, config=config(tmp_path), tools=stubs.tools())
    assert agents(result) == ["prove", "correct"]  # both lines read "}"


def test_a_different_postcondition_failure_stays_with_the_prover(tmp_path):
    other = program("r := 0; assert r == 0;")
    stubs = Stubs({
        other: evaluation(CandidateVerdict.VERIFICATION_FAILED, other,
                          diagnostics=(postcondition_failure(1),)),
        PROVED: CandidateVerdict.VERIFIED,
    })
    provider = FakeProvider([prover_reply(other), prover_reply(PROVED)])
    result = run_repair(BUGGY, provider=provider, config=config(tmp_path), tools=stubs.tools())
    assert agents(result) == ["prove", "prove"]
    assert result.status is PipelineStatus.VERIFIED_UNREVIEWED_CONTRACT


def test_a_clean_fuzz_signal_keeps_the_prover_going(tmp_path):
    stubs = Stubs({BUGGY: CandidateVerdict.VERIFICATION_FAILED, PROVED: CandidateVerdict.VERIFIED})
    provider = FakeProvider([prover_reply(BUGGY), prover_reply(PROVED)])
    result = run_repair(BUGGY, provider=provider, config=config(tmp_path, allow_execution=True),
                        oracle_id="max_integer", tools=stubs.tools())
    assert agents(result) == ["prove", "prove"]


def test_fuzz_failure_goes_to_the_corrector_with_counterexamples(tmp_path):
    stubs = Stubs({BUGGY: CandidateVerdict.VERIFICATION_FAILED, FIXED: CandidateVerdict.VERIFIED},
                  fuzz={BUGGY: WRONG})
    provider = FakeProvider([corrector_reply(FIXED)])
    result = run_repair(BUGGY, provider=provider, config=config(tmp_path, allow_execution=True,
                                                                approvals=APPROVED),
                        oracle_id="max_integer", tools=stubs.tools())
    assert agents(result) == ["correct"]
    assert result.status is PipelineStatus.VERIFIED_AND_TESTED
    message = user_message(provider, 0)
    assert "Failing test cases" in message
    assert "arguments: (3,)" in message and "observed: 0 (wrong_result)" in message
    assert f"expected: {ORACLE_RULES['max_integer']}" in message
    assert "max_integer" not in str(provider.requests)


def test_verified_but_failing_fuzz_goes_to_the_corrector(tmp_path):
    stubs = Stubs({BUGGY: CandidateVerdict.VERIFIED, FIXED: CandidateVerdict.VERIFIED}, fuzz={BUGGY: WRONG})
    provider = FakeProvider([corrector_reply(FIXED)])
    result = run_repair(BUGGY, provider=provider, config=config(tmp_path, allow_execution=True,
                                                                approvals=APPROVED),
                        oracle_id="max_integer", tools=stubs.tools())
    assert agents(result) == ["correct"]
    assert result.status is PipelineStatus.VERIFIED_AND_TESTED


def test_verified_but_wrong_when_the_corrector_cannot_fix_it(tmp_path):
    stubs = Stubs({BUGGY: CandidateVerdict.VERIFIED, WEAKENED: CandidateVerdict.CONTRACT_CHANGED},
                  fuzz={BUGGY: WRONG})
    provider = FakeProvider([corrector_reply(WEAKENED)])
    cfg = config(tmp_path, allow_execution=True, approvals=APPROVED,
                 budget=Budget(corrector_attempts=1))
    result = run_repair(BUGGY, provider=provider, config=cfg, oracle_id="max_integer", tools=stubs.tools())
    assert result.status is PipelineStatus.VERIFIED_BUT_WRONG
    assert result.final_source == BUGGY


def test_contract_suspect_stops_and_records_but_never_adopts_the_program(tmp_path):
    stubs = Stubs({BUGGY: CandidateVerdict.VERIFICATION_FAILED}, fuzz={BUGGY: WRONG})
    provider = FakeProvider([corrector_reply(FIXED, diagnosis="contract_suspect")])
    result = run_repair(BUGGY, provider=provider, config=config(tmp_path, allow_execution=True),
                        oracle_id="max_integer", tools=stubs.tools())
    assert result.status is PipelineStatus.NEEDS_CONTRACT_REVIEW
    assert result.final_source == BUGGY
    assert [source for source, _, _ in stubs.evaluations] == [BUGGY]  # the proposal was never evaluated
    step = read_steps(result.run_dir)[-1]
    assert step["diagnosis"] == "contract_suspect" and not step["adopted"]
    assert (result.run_dir / step["candidate"]).read_text(encoding="utf-8") == FIXED


@pytest.mark.parametrize("verdict", [
    CandidateVerdict.CONTRACT_CHANGED, CandidateVerdict.INTEGRITY_VIOLATION,
    CandidateVerdict.EXECUTABLE_CHANGED,
    CandidateVerdict.SYNTAX_ERROR, CandidateVerdict.RESOLUTION_ERROR, CandidateVerdict.TIMEOUT,
    CandidateVerdict.TOOL_ERROR, CandidateVerdict.NO_OBLIGATIONS, CandidateVerdict.UNKNOWN,
    CandidateVerdict.CONTRACT_CHECK_UNAVAILABLE,
])
def test_a_rejected_proposal_keeps_the_current_program(tmp_path, verdict):
    stubs = Stubs({WEAKENED: verdict, FIXED: CandidateVerdict.VERIFIED})
    provider = FakeProvider([corrector_reply(WEAKENED), corrector_reply(FIXED)])
    cfg = config(tmp_path, budget=Budget(prover_attempts=0))
    result = run_repair(BUGGY, provider=provider, config=cfg, tools=stubs.tools())
    steps = read_steps(result.run_dir)
    assert not steps[1]["adopted"]
    second = user_message(provider, 1)
    assert "r := 0;" in second.split("Dafny diagnostics")[0]  # the candidate is still the input
    assert f"feedback: {verdict.value}" in second  # only the feedback went into history
    assert result.final_source == FIXED


def test_a_failing_proposal_that_resolves_is_adopted(tmp_path):
    partial = program("r := x; assert false;")
    stubs = Stubs({partial: CandidateVerdict.VERIFICATION_FAILED, FIXED: CandidateVerdict.VERIFIED})
    provider = FakeProvider([corrector_reply(partial), corrector_reply(FIXED)])
    cfg = config(tmp_path, budget=Budget(prover_attempts=0))
    result = run_repair(BUGGY, provider=provider, config=cfg, tools=stubs.tools())
    assert read_steps(result.run_dir)[1]["adopted"]
    assert "assert false;" in user_message(provider, 1).split("Dafny diagnostics")[0]


def test_hidden_diagnostics_are_appended_but_never_adopted(tmp_path):
    hidden = evaluation(CandidateVerdict.RESOLUTION_ERROR, WEAKENED,
                        feedback="Dafny reported name or type errors.\n1. candidate.dfy line 4: unresolved y")
    stubs = Stubs({WEAKENED: CandidateVerdict.CONTRACT_CHECK_UNAVAILABLE, ("nocontract", WEAKENED): hidden,
                   FIXED: CandidateVerdict.VERIFIED})
    provider = FakeProvider([corrector_reply(WEAKENED), corrector_reply(FIXED)])
    cfg = config(tmp_path, budget=Budget(prover_attempts=0))
    result = run_repair(BUGGY, provider=provider, config=cfg, tools=stubs.tools())
    step = read_steps(result.run_dir)[1]
    assert not step["adopted"]
    assert step["feedback_evaluation"]["verdict"] == "resolution_error"
    assert step["detail"]["evaluation"]["verdict"] == "contract_check_unavailable"
    assert "unresolved y" in step["feedback"] and "unresolved y" in user_message(provider, 1)
    assert (WEAKENED, None, None) in stubs.evaluations


def test_hidden_evaluation_that_verifies_adds_nothing(tmp_path):
    stubs = Stubs({WEAKENED: CandidateVerdict.CONTRACT_CHECK_UNAVAILABLE,
                   ("nocontract", WEAKENED): CandidateVerdict.VERIFIED, FIXED: CandidateVerdict.VERIFIED})
    provider = FakeProvider([corrector_reply(WEAKENED), corrector_reply(FIXED)])
    cfg = config(tmp_path, budget=Budget(prover_attempts=0))
    result = run_repair(BUGGY, provider=provider, config=cfg, tools=stubs.tools())
    step = read_steps(result.run_dir)[1]
    assert step["feedback"] == "feedback: contract_check_unavailable" and not step["adopted"]


def test_translate_verified_program_finishes_without_repair(tmp_path):
    stubs = Stubs({("nocontract", FIXED): CandidateVerdict.VERIFIED})
    provider = FakeProvider([translator_reply(FIXED)])
    result = run_translate("Return x.", SIGNATURE, provider=provider, config=config(tmp_path),
                           tools=stubs.tools())
    assert result.status is PipelineStatus.VERIFIED_UNREVIEWED_CONTRACT
    assert result.frozen_contract == CONTRACT and result.final_source == FIXED
    assert stubs.evaluations == [(FIXED, None, None)]


def test_translate_freeze_failure_gets_hidden_diagnostics(tmp_path):
    bad = program("r := y;")
    check = TranslationCheck(("layout problem",), IntegrityCheck(True, ()), None,
                             "raw /tmp/x/candidate.dfy error")
    hidden = evaluation(CandidateVerdict.RESOLUTION_ERROR, bad,
                        feedback="Dafny reported name or type errors: y")
    stubs = Stubs({("nocontract", bad): hidden, ("nocontract", FIXED): CandidateVerdict.VERIFIED},
                  translation={bad: check})
    provider = FakeProvider([translator_reply(bad), translator_reply(FIXED)])
    result = run_translate("Return x.", SIGNATURE, provider=provider, config=config(tmp_path),
                           tools=stubs.tools())
    assert result.status is PipelineStatus.VERIFIED_UNREVIEWED_CONTRACT
    second = user_message(provider, 1)
    assert "layout problem" in second and "type errors: y" in second
    assert "/tmp/x" not in second
    assert not read_steps(result.run_dir)[0]["adopted"]


def test_translate_textual_problem_runs_no_dafny(tmp_path):
    bad = program("r := x;").replace("Copy", "Other")
    check = TranslationCheck(("signature differs",), IntegrityCheck(True, ()), None, None)
    stubs = Stubs({("nocontract", FIXED): CandidateVerdict.VERIFIED}, translation={bad: check})
    provider = FakeProvider([translator_reply(bad), translator_reply(FIXED)])
    run_translate("Return x.", SIGNATURE, provider=provider, config=config(tmp_path), tools=stubs.tools())
    assert [source for source, _, _ in stubs.evaluations] == [FIXED]


def test_translate_verification_failure_enters_the_repair_loop(tmp_path):
    stubs = Stubs({("nocontract", BUGGY): CandidateVerdict.VERIFICATION_FAILED,
                   PROVED: CandidateVerdict.VERIFIED})
    provider = FakeProvider([translator_reply(BUGGY), prover_reply(PROVED)])
    result = run_translate("Return x.", SIGNATURE, provider=provider, config=config(tmp_path),
                           tools=stubs.tools())
    assert agents(result) == ["translate", "prove"]
    assert result.status is PipelineStatus.VERIFIED_UNREVIEWED_CONTRACT


def test_translate_verified_but_failing_fuzz_goes_to_the_corrector(tmp_path):
    stubs = Stubs({("nocontract", BUGGY): CandidateVerdict.VERIFIED, FIXED: CandidateVerdict.VERIFIED},
                  fuzz={BUGGY: WRONG})
    provider = FakeProvider([translator_reply(BUGGY), corrector_reply(FIXED)])
    result = run_translate("Return x.", SIGNATURE, provider=provider, config=config(tmp_path,
                                                                                    allow_execution=True),
                           oracle_id="max_integer", tools=stubs.tools())
    assert agents(result) == ["translate", "correct"]
    assert "Return x." in user_message(provider, 1)  # the Corrector sees the requirements
    assert result.status is PipelineStatus.VERIFIED_UNREVIEWED_CONTRACT and result.tested
