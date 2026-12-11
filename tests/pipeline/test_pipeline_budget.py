"""Budget accounting and stop conditions (06.5 test 2), with stubbed Dafny."""

import json

import pytest
from pipeline_testkit import (  # noqa: F401  (no_dafny is an autouse fixture)
    BUGGY,
    FIXED,
    PROVED,
    SIGNATURE,
    WEAKENED,
    Stubs,
    config,
    corrector_reply,
    no_dafny,
    prover_reply,
    translator_reply,
    with_usage,
)

from dafny_agents.agents.candidate import CandidateVerdict
from dafny_agents.llm.errors import (
    ProviderConfigError,
    ProviderError,
    ProviderRequestError,
    ProviderUnavailable,
)
from dafny_agents.llm.testing import FakeProvider
from dafny_agents.pipeline import Budget, PipelineStatus, read_steps, run_repair, run_translate
from dafny_agents.pipeline.budget import BudgetTracker, estimate_usage, request_bytes

REJECTED = {WEAKENED: CandidateVerdict.CONTRACT_CHANGED, FIXED: CandidateVerdict.VERIFIED,
            PROVED: CandidateVerdict.VERIFIED}


def run(tmp_path, script, budget=Budget(), stubs=None, **kwargs):
    stubs = stubs or Stubs(REJECTED)
    provider = FakeProvider(script)
    result = run_repair(BUGGY, provider=provider, config=config(tmp_path, budget=budget, **kwargs),
                        tools=stubs.tools())
    return result, provider, stubs


def test_max_model_calls_ends_the_run(tmp_path):
    result, provider, _ = run(tmp_path, [corrector_reply(WEAKENED)] * 2,
                              Budget(max_model_calls=2, prover_attempts=0))
    assert result.status is PipelineStatus.BUDGET_EXHAUSTED and result.reason == "max_model_calls"
    assert result.model_calls == 2 and provider.remaining == 0
    assert result.final_source == BUGGY  # the best attempt is kept


def test_max_total_tokens_ends_the_run(tmp_path):
    result, provider, _ = run(tmp_path, [with_usage(corrector_reply(WEAKENED), 100, 50)],
                              Budget(max_total_tokens=150, prover_attempts=0))
    assert result.status is PipelineStatus.BUDGET_EXHAUSTED and result.reason == "max_total_tokens"
    assert result.usage.input_tokens == 100 and result.usage.output_tokens == 50


def test_wall_time_ends_the_run_before_the_next_step(tmp_path):
    stubs = Stubs(REJECTED)
    real = stubs.evaluate

    def slow(source, **kwargs):
        stubs.clock.now += 1000
        return real(source, **kwargs)

    stubs.evaluate = slow
    result, provider, _ = run(tmp_path, [], Budget(max_wall_seconds=10), stubs=stubs)
    assert result.status is PipelineStatus.BUDGET_EXHAUSTED and result.reason == "max_wall_seconds"
    assert provider.requests == []
    assert result.wall_seconds >= 1000  # the record shows the real overrun


@pytest.mark.parametrize(("budget", "script", "reason"), [
    (Budget(prover_attempts=0, corrector_attempts=1), [corrector_reply(WEAKENED)], "corrector_attempts"),
    (Budget(prover_attempts=1, corrector_attempts=0), [prover_reply(WEAKENED)], "corrector_attempts"),
])
def test_agent_attempt_limits_end_the_run(tmp_path, budget, script, reason):
    result, provider, _ = run(tmp_path, script, budget)
    assert result.status is PipelineStatus.BUDGET_EXHAUSTED and result.reason == reason
    assert provider.remaining == 0


def test_translator_attempts_end_the_run(tmp_path):
    provider = FakeProvider(["not json", "{}"])
    result = run_translate("Return x.", SIGNATURE, provider=provider, config=config(tmp_path),
                           tools=Stubs().tools())
    assert result.status is PipelineStatus.BUDGET_EXHAUSTED and result.reason == "translator_attempts"
    assert result.attempts == 2 and result.final_source is None


def test_a_malformed_reply_counts_as_an_attempt_and_its_tokens_count(tmp_path):
    result, provider, _ = run(tmp_path, [with_usage("not json", 100, 7), corrector_reply(FIXED)],
                              Budget(prover_attempts=1))
    steps = read_steps(result.run_dir)
    assert [step["kind"] for step in steps[1:]] == ["prove", "correct"]
    assert steps[1]["agent_status"] == "malformed"
    assert result.attempts == 2 and result.status is PipelineStatus.VERIFIED_UNREVIEWED_CONTRACT
    assert result.usage.input_tokens >= 100 and steps[1]["calls"][0]["usage"]["output_tokens"] == 7
    assert "not valid json" in provider.requests[1].messages[-1].content  # the error became feedback


@pytest.mark.parametrize("error", [ProviderUnavailable("down"), ProviderError("not a chat completion")])
def test_backoff_retry_counts_calls_but_not_attempts(tmp_path, error):
    result, provider, stubs = run(tmp_path, [error, prover_reply(PROVED)],
                                  Budget(prover_attempts=1, provider_retry_backoff=7))
    assert result.status is PipelineStatus.VERIFIED_UNREVIEWED_CONTRACT
    assert result.model_calls == 2 and result.attempts == 1
    assert stubs.sleeps == [7]
    calls = read_steps(result.run_dir)[1]["calls"]
    assert [call["is_retry"] for call in calls] == [False, True]
    assert len(provider.requests) == 2


def test_the_backoff_retry_needs_a_model_call_left(tmp_path):
    result, provider, _ = run(tmp_path, [ProviderUnavailable("down")], Budget(max_model_calls=1))
    assert result.status is PipelineStatus.BUDGET_EXHAUSTED and result.reason == "max_model_calls"
    assert len(provider.requests) == 1


def test_a_second_unavailability_is_a_provider_failure(tmp_path):
    result, _, _ = run(tmp_path, [ProviderUnavailable("down"), ProviderUnavailable("still down")])
    assert result.status is PipelineStatus.PROVIDER_FAILURE and result.model_calls == 2


def test_provider_rejected_is_a_provider_failure(tmp_path):
    result, _, stubs = run(tmp_path, [ProviderRequestError("400")])
    assert result.status is PipelineStatus.PROVIDER_FAILURE and result.model_calls == 1
    assert stubs.sleeps == []


def test_missing_usage_is_estimated_and_flagged(tmp_path):
    result, provider, _ = run(tmp_path, [prover_reply(PROVED)])
    call = read_steps(result.run_dir)[1]["calls"][0]
    expected = estimate_usage(provider.requests[0], provider.settings.max_output_tokens)
    assert call["usage_estimated"] is True
    assert call["usage"]["output_tokens"] == provider.settings.max_output_tokens
    assert call["usage"]["input_tokens"] == -(-request_bytes(provider.requests[0]) // 3)
    assert (result.usage.input_tokens, result.usage.output_tokens) == (expected.input_tokens,
                                                                       expected.output_tokens)
    totals = json.loads((result.run_dir / "run.json").read_text(encoding="utf-8"))["totals"]
    assert totals["estimated_calls"] == 1


def test_reported_usage_is_not_flagged(tmp_path):
    result, _, _ = run(tmp_path, [with_usage(prover_reply(PROVED), 10, 20)])
    call = read_steps(result.run_dir)[1]["calls"][0]
    assert call["usage_estimated"] is False and call["usage"]["input_tokens"] == 10


def test_provider_config_error_propagates_and_the_run_is_still_recorded(tmp_path):
    with pytest.raises(ProviderConfigError):
        run(tmp_path, [ProviderConfigError("API key variable LLM_API_KEY is not set")])
    (run_dir,) = (tmp_path / "runs").iterdir()
    record = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    assert record["status"] is None and record["error"] == "ProviderConfigError"


def test_budget_validation():
    with pytest.raises(ValueError):
        Budget(max_model_calls=-1)
    with pytest.raises(ValueError):
        Budget(max_wall_seconds=0)


def test_tracker_blocks_on_each_limit():
    clock = iter([0.0, 0.0, 100.0]).__next__
    tracker = BudgetTracker(Budget(max_model_calls=1, max_wall_seconds=50), clock)
    assert tracker.call_blocker() is None
    tracker.record_call(None, None, 10)
    assert tracker.call_blocker().value == "max_model_calls"
    assert tracker.estimated_calls == 1 and tracker.output_tokens == 10
