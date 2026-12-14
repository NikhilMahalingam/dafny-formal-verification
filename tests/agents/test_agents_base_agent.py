import dataclasses
import json

import pytest

from dafny_agents.agents.base import Agent, AgentResult, AgentStatus, BaseAgent, CallSummary
from dafny_agents.agents.messages import AgentInput
from dafny_agents.agents.prompting import PROMPTING_VERSION
from dafny_agents.agents.schemas import ProverResponse
from dafny_agents.llm.errors import (
    ContentFiltered,
    EmptyResponse,
    ProviderConfigError,
    ProviderError,
    ProviderRequestError,
    ProviderUnavailable,
    TruncatedResponse,
)
from dafny_agents.llm.testing import FakeProvider
from dafny_agents.llm.types import ChatMessage, ChatResponse, TokenUsage

TASK = AgentInput(requirements=None, signature=None, candidate_source="method M() {}",
                  frozen_contract=None)
VALID = json.dumps({"program": "method M() {}", "notes": "nothing to add"})
USAGE = TokenUsage(input_tokens=120, output_tokens=30)


class ToyAgent(BaseAgent[ProverResponse]):
    name = "toy"
    PROMPT_VERSION = "toy-1"
    response_model = ProverResponse

    def build_messages(self, task):
        return [ChatMessage("system", "Reply in json."),
                ChatMessage("user", task.candidate_source or "")]


def _response(content, *, finish_reason="stop", usage=USAGE):
    return ChatResponse(content=content, reasoning_content=None, finish_reason=finish_reason,
                        usage=usage, model="served-model", response_id="resp-1", latency_seconds=1.5)


def test_valid_reply_is_proposed_with_one_request_and_call_metadata():
    provider = FakeProvider([_response(VALID)])
    result = ToyAgent(provider, max_output_tokens=500).propose(TASK, request_id="step-1")

    assert len(provider.requests) == 1
    request = provider.requests[0]
    assert isinstance(request.messages, tuple) and request.json_mode
    assert request.max_output_tokens == 500 and request.request_id == "step-1"
    assert result.status is AgentStatus.PROPOSED
    assert result.agent == "toy" and result.error is None
    assert result.response == ProverResponse(program="method M() {}", notes="nothing to add")
    assert result.prompt_version == f"toy-1+{PROMPTING_VERSION}"
    assert result.call == CallSummary(
        request_id="step-1", model="served-model", usage=USAGE, latency_seconds=1.5,
        finish_reason="stop", response_id="resp-1", error_type=None)


def test_call_summary_holds_no_bodies():
    assert {field.name for field in dataclasses.fields(CallSummary)} == {
        "request_id", "model", "usage", "latency_seconds", "finish_reason", "response_id", "error_type"}
    result = ToyAgent(FakeProvider([VALID])).propose(TASK)
    assert result.call.usage is None
    assert "method M()" not in repr(result.call)


def test_malformed_reply_keeps_usage_and_gives_feedback():
    provider = FakeProvider([_response('{"program": "method M() {}"}')])
    result = ToyAgent(provider).propose(TASK)
    assert len(provider.requests) == 1
    assert result.status is AgentStatus.MALFORMED
    assert result.response is None
    assert "notes: Field required" in result.error
    assert result.call.usage == USAGE and result.call.model == "served-model"


def test_invalid_json_is_malformed():
    result = ToyAgent(FakeProvider(["Sure! Here is the program."])).propose(TASK)
    assert result.status is AgentStatus.MALFORMED
    assert "not valid json" in result.error


@pytest.mark.parametrize("kind", [EmptyResponse, TruncatedResponse, ContentFiltered])
def test_empty_truncated_and_filtered_keep_partial_usage(kind):
    partial = _response("{\"program\": \"meth", finish_reason="length")
    provider = FakeProvider([kind("secret detail https://host/v1", request_id="r", response=partial)])
    result = ToyAgent(provider).propose(TASK, request_id="r")
    assert len(provider.requests) == 1
    assert result.status is AgentStatus.EMPTY
    assert result.call.usage == USAGE and result.call.error_type == kind.__name__
    assert result.call.finish_reason == "length"
    assert "secret detail" not in result.error and "host" not in result.error


def test_empty_without_partial_response_has_no_usage():
    result = ToyAgent(FakeProvider([EmptyResponse("blank")])).propose(TASK)
    assert result.status is AgentStatus.EMPTY
    assert result.call.usage is None and result.call.model is None
    assert result.call.latency_seconds >= 0


@pytest.mark.parametrize(("error", "status"), [
    (ProviderUnavailable("timeout talking to https://host"), AgentStatus.PROVIDER_UNAVAILABLE),
    (ProviderRequestError("400 bad request body ..."), AgentStatus.PROVIDER_REJECTED),
])
def test_provider_errors_map_to_statuses(error, status):
    provider = FakeProvider([error])
    result = ToyAgent(provider).propose(TASK)
    assert len(provider.requests) == 1
    assert result.status is status
    assert result.response is None
    assert result.call.error_type == type(error).__name__
    assert "host" not in result.error and "body" not in result.error


def test_provider_config_error_propagates():
    provider = FakeProvider([ProviderConfigError("missing LLM_API_KEY")])
    with pytest.raises(ProviderConfigError):
        ToyAgent(provider).propose(TASK)
    assert len(provider.requests) == 1


def test_bare_provider_error_maps_to_unavailable():
    # Ruling 4: e.g. a 200 reply that is not a chat completion must not stop a run.
    provider = FakeProvider([ProviderError("unclassified reply from https://host")])
    result = ToyAgent(provider).propose(TASK)
    assert len(provider.requests) == 1
    assert result.status is AgentStatus.PROVIDER_UNAVAILABLE
    assert result.call.error_type == "ProviderError"
    assert "host" not in result.error


def test_unexpected_exceptions_propagate():
    with pytest.raises(AssertionError, match="script exhausted"):
        ToyAgent(FakeProvider([])).propose(TASK)
    with pytest.raises(KeyError):
        ToyAgent(FakeProvider([KeyError("bug")])).propose(TASK)


def test_each_propose_is_exactly_one_request():
    provider = FakeProvider([VALID, "garbage", ProviderUnavailable("x")])
    agent = ToyAgent(provider)
    statuses = [agent.propose(TASK).status for _ in range(3)]
    assert statuses == [AgentStatus.PROPOSED, AgentStatus.MALFORMED, AgentStatus.PROVIDER_UNAVAILABLE]
    assert len(provider.requests) == 3 and provider.remaining == 0


def test_base_agent_is_abstract_and_satisfies_the_protocol():
    with pytest.raises(TypeError):
        BaseAgent(FakeProvider([]))  # type: ignore[abstract]
    agent: Agent[ProverResponse] = ToyAgent(FakeProvider([VALID]))
    assert isinstance(agent.propose(TASK), AgentResult)
