"""Contract review (06.5 test 4, minus the CLI TTY case): approvals matched by sha256 only."""

import json
from datetime import UTC, datetime

import pytest
from pipeline_testkit import (  # noqa: F401  (no_dafny is an autouse fixture)
    BUGGY,
    CONTRACT,
    FIXED,
    OTHER_CONTRACT,
    SIGNATURE,
    Stubs,
    config,
    no_dafny,
    translator_reply,
)

from dafny_agents.agents.candidate import CandidateVerdict, VacuityStatus
from dafny_agents.llm.testing import FakeProvider
from dafny_agents.pipeline import (
    ContractApproval,
    PipelineStatus,
    ReviewDecision,
    ReviewState,
    load_approvals,
    read_steps,
    review_contract,
    run_repair,
    run_translate,
)

STAMP = "2026-12-10T00:00:00+00:00"
MATCHING = ContractApproval(CONTRACT.sha256, "alice", STAMP, "approvals_file")
OTHER = ContractApproval(OTHER_CONTRACT.sha256, "bob", STAMP, "approvals_file")


def repair(tmp_path, stubs=None, **kwargs):
    stubs = stubs or Stubs({FIXED: CandidateVerdict.VERIFIED})
    return run_repair(FIXED, provider=FakeProvider([]), config=config(tmp_path, **kwargs),
                      tools=stubs.tools())


def test_without_an_approval_the_best_status_is_unreviewed(tmp_path):
    result = repair(tmp_path)
    assert result.status is PipelineStatus.VERIFIED_UNREVIEWED_CONTRACT and not result.contract_reviewed


def test_unreviewed_stays_unreviewed_even_when_fuzzing_passes(tmp_path):
    result = run_repair(FIXED, provider=FakeProvider([]), config=config(tmp_path, allow_execution=True),
                        oracle_id="max_integer", tools=Stubs({FIXED: CandidateVerdict.VERIFIED}).tools())
    assert result.status is PipelineStatus.VERIFIED_UNREVIEWED_CONTRACT and result.tested


def test_an_approval_whose_hash_does_not_match_is_ignored(tmp_path):
    result = repair(tmp_path, approvals=(OTHER,))
    assert result.status is PipelineStatus.VERIFIED_UNREVIEWED_CONTRACT
    assert not (result.run_dir / "approvals.jsonl").exists()


def test_a_matching_approval_counts_and_is_recorded(tmp_path):
    asked = []
    result = repair(tmp_path, approvals=(OTHER, MATCHING), reviewer=asked.append)
    assert result.status is PipelineStatus.VERIFIED_UNTESTED and result.contract_reviewed
    assert asked == []  # a matching approval needs no reviewer
    assert load_approvals(result.run_dir / "approvals.jsonl") == (MATCHING,)


def test_a_reviewer_approval_counts(tmp_path):
    seen = []

    def reviewer(frozen):
        seen.append(frozen)
        return ReviewDecision(True, "carol")

    result = repair(tmp_path, reviewer=reviewer)
    assert seen == [CONTRACT] and result.status is PipelineStatus.VERIFIED_UNTESTED
    (approval,) = load_approvals(result.run_dir / "approvals.jsonl")
    assert (approval.sha256, approval.reviewer, approval.how) == (CONTRACT.sha256, "carol", "interactive")


def test_declining_gives_contract_rejected_by_reviewer(tmp_path):
    result = repair(tmp_path, reviewer=lambda frozen: ReviewDecision(False, "dave", "too weak"))
    assert result.status is PipelineStatus.CONTRACT_REJECTED_BY_REVIEWER
    assert result.model_calls == 0 and result.final_source is None
    review = read_steps(result.run_dir)[0]["detail"]["review"]
    assert review["state"] == "declined" and review["comment"] == "too weak"


def test_translate_decline_retries_the_translator_with_the_comment(tmp_path):
    decisions = iter([ReviewDecision(False, "erin", "ensures is too weak"), ReviewDecision(True, "erin")])
    stubs = Stubs({("nocontract", FIXED): CandidateVerdict.VERIFIED})
    provider = FakeProvider([translator_reply(FIXED), translator_reply(FIXED)])
    result = run_translate("Return x.", SIGNATURE, provider=provider,
                           config=config(tmp_path,
                                         reviewer=lambda frozen: next(decisions)), tools=stubs.tools())
    assert result.status is PipelineStatus.VERIFIED_UNTESTED
    assert "ensures is too weak" in provider.requests[1].messages[-1].content


def test_translator_history_does_not_reach_the_repair_agents(tmp_path):
    decisions = iter([ReviewDecision(False, "erin", "ensures is too weak"), ReviewDecision(True, "erin")])
    stubs = Stubs({("nocontract", BUGGY): CandidateVerdict.VERIFICATION_FAILED,
                   FIXED: CandidateVerdict.VERIFIED})
    provider = FakeProvider([translator_reply(BUGGY), translator_reply(BUGGY), json.dumps(
        {"program": FIXED, "notes": "Added an assertion."})])
    result = run_translate("Return x.", SIGNATURE, provider=provider,
                           config=config(tmp_path,
                                         reviewer=lambda frozen: next(decisions)), tools=stubs.tools())
    assert result.status is PipelineStatus.VERIFIED_UNTESTED
    prover_prompt = provider.requests[2].messages[-1].content
    assert "ensures is too weak" not in prover_prompt and "contract again" not in prover_prompt


def test_translate_decline_without_attempts_left_stops(tmp_path):
    stubs = Stubs({("nocontract", FIXED): CandidateVerdict.VERIFIED})
    provider = FakeProvider([translator_reply(FIXED)] * 2)
    result = run_translate("Return x.", SIGNATURE, provider=provider,
                           config=config(tmp_path, reviewer=lambda frozen: ReviewDecision(False, "erin")),
                           tools=stubs.tools())
    assert result.status is PipelineStatus.CONTRACT_REJECTED_BY_REVIEWER and result.model_calls == 2


@pytest.mark.parametrize("status", [VacuityStatus.VACUOUS, VacuityStatus.UNAVAILABLE])
def test_a_vacuous_or_unprobed_contract_rejects_the_input(tmp_path, status):
    result = repair(tmp_path, stubs=Stubs({FIXED: CandidateVerdict.VERIFIED}, vacuity=status),
                    approvals=(MATCHING,))
    assert result.status is PipelineStatus.INPUT_REJECTED and result.model_calls == 0


def test_translate_vacuous_contract_is_feedback(tmp_path):
    stubs = Stubs({("nocontract", FIXED): CandidateVerdict.VERIFIED}, vacuity=VacuityStatus.VACUOUS)
    provider = FakeProvider([translator_reply(FIXED)] * 2)
    result = run_translate("Return x.", SIGNATURE, provider=provider, config=config(tmp_path),
                           tools=stubs.tools())
    assert result.status is PipelineStatus.BUDGET_EXHAUSTED
    assert "probe: vacuous" in provider.requests[1].messages[-1].content


def test_an_input_that_fails_integrity_is_rejected(tmp_path):
    result = repair(tmp_path, stubs=Stubs({FIXED: CandidateVerdict.INTEGRITY_VIOLATION}))
    assert result.status is PipelineStatus.INPUT_REJECTED


def test_review_contract_unavailable_without_approval_or_reviewer():
    outcome = review_contract(CONTRACT, (OTHER,), None, now=lambda: datetime(2026, 12, 10, tzinfo=UTC))
    assert outcome.state is ReviewState.UNAVAILABLE and not outcome.reviewed


def test_contract_approval_validation():
    with pytest.raises(ValueError):
        ContractApproval("ABC", "x", STAMP, "approvals_file")
    with pytest.raises(ValueError):
        ContractApproval(CONTRACT.sha256, " ", STAMP, "approvals_file")
    with pytest.raises(ValueError):
        ContractApproval.from_dict({"sha256": CONTRACT.sha256})


def test_load_approvals_reads_a_list_or_json_lines(tmp_path):
    listed = tmp_path / "list.json"
    listed.write_text(json.dumps([MATCHING.to_dict(), OTHER.to_dict()]), encoding="utf-8")
    lines = tmp_path / "lines.jsonl"
    lines.write_text(json.dumps(MATCHING.to_dict()) + "\n\n" + json.dumps(OTHER.to_dict()) + "\n",
                     encoding="utf-8")
    assert load_approvals(listed) == load_approvals(lines) == (MATCHING, OTHER)


def test_buggy_input_review_happens_before_any_model_call(tmp_path):
    result = run_repair(BUGGY, provider=FakeProvider([]),
                        config=config(tmp_path, reviewer=lambda frozen: ReviewDecision(False, "f")),
                        tools=Stubs().tools())
    assert result.status is PipelineStatus.CONTRACT_REJECTED_BY_REVIEWER and result.model_calls == 0
