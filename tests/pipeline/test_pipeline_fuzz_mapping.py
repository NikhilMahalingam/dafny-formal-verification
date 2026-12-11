"""Mapping fuzzing results to pipeline outcomes (06.5 test 3), with stub ``FuzzingResult``s."""

import pytest
from pipeline_testkit import (  # noqa: F401  (no_dafny is an autouse fixture)
    BUGGY,
    CONTRACT,
    FIXED,
    PROVED,
    Stubs,
    config,
    corrector_reply,
    failure,
    fuzz_result,
    no_dafny,
    prover_reply,
)

from dafny_agents.agents.candidate import CandidateVerdict
from dafny_agents.fuzzing.fuzzer import FailureCategory, FuzzingStatus
from dafny_agents.llm.testing import FakeProvider
from dafny_agents.oracles import ORACLE_RULES
from dafny_agents.pipeline import (
    ContractApproval,
    FuzzOutcome,
    PipelineStatus,
    classify_fuzzing,
    read_steps,
    run_repair,
)

RULE = ORACLE_RULES["array_max"]
APPROVED = (ContractApproval(CONTRACT.sha256, "tester", "2026-12-10T00:00:00+00:00", "approvals_file"),)


@pytest.mark.parametrize(("result", "outcome"), [
    (fuzz_result(FuzzingStatus.PASSED), FuzzOutcome.PASSED),
    (fuzz_result(FuzzingStatus.PASSED, planned=0), FuzzOutcome.UNAVAILABLE),
    (fuzz_result(FuzzingStatus.PASSED, planned=3, attempted=2, passed=2), FuzzOutcome.UNAVAILABLE),
    (fuzz_result(FuzzingStatus.PASSED, planned=3, attempted=3, passed=2), FuzzOutcome.UNAVAILABLE),
    (fuzz_result(FuzzingStatus.COMPILATION_FAILED, planned=3, attempted=0, passed=0),
     FuzzOutcome.UNAVAILABLE),
    (fuzz_result(FuzzingStatus.EVALUATION_ERROR, planned=0), FuzzOutcome.UNAVAILABLE),
    (fuzz_result(FuzzingStatus.EVALUATION_ERROR, failures=(failure(FailureCategory.ORACLE_ERROR),)),
     FuzzOutcome.HARNESS_ERROR),
    (fuzz_result(FuzzingStatus.EVALUATION_ERROR, failures=(failure(FailureCategory.INVALID_INPUT,
                                                                   actual=None),)),
     FuzzOutcome.HARNESS_ERROR),
    (fuzz_result(FuzzingStatus.INCORRECT_OUTPUT, failures=(
        failure(FailureCategory.INCORRECT_OUTPUT), failure(FailureCategory.ADAPTER_ERROR, actual=None))),
     FuzzOutcome.HARNESS_ERROR),
    (fuzz_result(FuzzingStatus.INCORRECT_OUTPUT, failures=(failure(FailureCategory.INCORRECT_OUTPUT),)),
     FuzzOutcome.FAILURES),
    (fuzz_result(FuzzingStatus.RUNTIME_ERROR, failures=(failure(FailureCategory.RUNTIME_ERROR,
                                                                actual=None),)),
     FuzzOutcome.FAILURES),
    (fuzz_result(FuzzingStatus.TIMEOUT, failures=(failure(FailureCategory.TIMEOUT, actual=None),)),
     FuzzOutcome.FAILURES),
])
def test_classify_fuzzing(result, outcome):
    assert classify_fuzzing(result, RULE).outcome is outcome


def test_views_come_from_arguments_actual_and_category_only():
    result = fuzz_result(FuzzingStatus.INCORRECT_OUTPUT, failures=(
        failure(FailureCategory.INCORRECT_OUTPUT, ([1, 5],), 1, index=0),
        failure(FailureCategory.RUNTIME_ERROR, ([2],), None, index=1),
        failure(FailureCategory.TIMEOUT, ([3],), None, index=2),
    ))
    views = classify_fuzzing(result, RULE).views
    assert [(view.arguments, view.observed, view.outcome) for view in views] == [
        (([1, 5],), 1, "wrong_result"), (([2],), None, "runtime_error"), (([3],), None, "timeout")]
    assert all(view.expected_description == RULE for view in views)
    assert "99" not in repr(views)  # FuzzFailure.expected never reaches a view


def run(tmp_path, verdicts, fuzz, script, **kwargs):
    stubs = Stubs(verdicts, fuzz={BUGGY: fuzz})
    provider = FakeProvider(script)
    result = run_repair(BUGGY, provider=provider, config=config(tmp_path, allow_execution=True, **kwargs),
                        oracle_id="array_max", tools=stubs.tools())
    return result, provider


def test_a_pass_with_zero_planned_cases_is_not_tested(tmp_path):
    result, _ = run(tmp_path, {BUGGY: CandidateVerdict.VERIFIED}, fuzz_result(FuzzingStatus.PASSED,
                                                                              planned=0),
                    [], approvals=APPROVED)
    assert result.status is PipelineStatus.VERIFIED_UNTESTED and not result.tested
    assert "fuzz_unavailable" in result.reason


def test_compilation_failure_is_fuzz_unavailable_and_never_calls_the_corrector(tmp_path):
    compile_failed = fuzz_result(FuzzingStatus.COMPILATION_FAILED, planned=3, attempted=0, passed=0)
    result, provider = run(tmp_path, {BUGGY: CandidateVerdict.VERIFIED}, compile_failed, [],
                           approvals=APPROVED)
    assert result.status is PipelineStatus.VERIFIED_UNTESTED and provider.requests == []
    step = read_steps(result.run_dir)[1]
    assert step["kind"] == "fuzz" and step["verdict"] == "fuzz_unavailable"


def test_compilation_failure_on_an_unverified_program_goes_to_the_prover(tmp_path):
    compile_failed = fuzz_result(FuzzingStatus.COMPILATION_FAILED, planned=3, attempted=0, passed=0)
    result, _ = run(tmp_path, {PROVED: CandidateVerdict.VERIFIED}, compile_failed, [prover_reply(PROVED)])
    assert [step["kind"] for step in read_steps(result.run_dir)] == ["input", "fuzz", "prove", "fuzz"]


def test_oracle_error_is_an_evaluation_error_shown_to_no_model(tmp_path):
    broken = fuzz_result(FuzzingStatus.EVALUATION_ERROR, failures=(failure(FailureCategory.ORACLE_ERROR),))
    result, provider = run(tmp_path, {}, broken, [])
    assert result.status is PipelineStatus.EVALUATION_ERROR and provider.requests == []
    assert read_steps(result.run_dir)[-1]["fuzz"]["failures"][0]["category"] == "ORACLE_ERROR"


def test_incorrect_output_goes_to_the_corrector_with_views(tmp_path):
    wrong = fuzz_result(FuzzingStatus.INCORRECT_OUTPUT, failures=(
        failure(FailureCategory.INCORRECT_OUTPUT, ([1, 5],), 1),))
    result, provider = run(tmp_path, {FIXED: CandidateVerdict.VERIFIED}, wrong, [corrector_reply(FIXED)])
    message = provider.requests[0].messages[-1].content
    assert "arguments: ([1, 5],)" in message and "observed: 1 (wrong_result)" in message
    assert f"expected: {RULE}" in message
    assert "SECRET-ERROR" not in message and "array_max" not in message
    assert result.tested
