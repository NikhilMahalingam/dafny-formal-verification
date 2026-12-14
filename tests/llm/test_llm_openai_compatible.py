import json

import httpx2
import openai
import pytest

from dafny_agents.llm import (
    ChatMessage, ChatRequest, ContentFiltered, EmptyResponse, LLMSettings, OpenAICompatibleProvider,
    ProviderConfigError, ProviderError, ProviderRequestError, ProviderUnavailable, TokenUsage,
    TruncatedResponse,
)


BASE_URL = "https://llm.example.test/v1"
REQUEST = ChatRequest(
    messages=(ChatMessage("system", "Reply in json."), ChatMessage("user", "Say ok.")),
    request_id="unit-1")


def completion_body(content='{"ok": true}', finish_reason="stop", usage=None, reasoning=None):
    message = {"role": "assistant", "content": content}
    if reasoning is not None:
        message["reasoning_content"] = reasoning
    body = {
        "id": "resp-123", "object": "chat.completion", "created": 1, "model": "served-model",
        "choices": [{"index": 0, "finish_reason": finish_reason, "message": message}],
    }
    if usage is not None:
        body["usage"] = usage
    return body


class Transport:
    """Records every request and answers with a fixed response or raises a transport error."""

    def __init__(self, status=200, body=None, raises=None):
        self.status = status
        self.body = completion_body() if body is None else body
        self.raises = raises
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if self.raises is not None:
            raise self.raises(request)
        return httpx2.Response(self.status, json=self.body)

    @property
    def sent(self) -> dict:
        return json.loads(self.requests[-1].content)


def make_provider(transport, settings=None, api_key="test-key"):
    # The client keeps the SDK's default retry count; the provider must turn retries off itself.
    client = openai.OpenAI(base_url=BASE_URL, api_key=api_key,
                           http_client=httpx2.Client(transport=httpx2.MockTransport(transport)))
    return OpenAICompatibleProvider(settings or LLMSettings(base_url=BASE_URL), client=client)


# Request mapping


def test_request_body_has_model_messages_json_mode_and_max_tokens():
    transport = Transport()
    make_provider(transport).complete(REQUEST)
    body = transport.sent
    assert transport.requests[-1].url.path.endswith("/chat/completions")
    assert body["model"] == "deepseek-flash"
    assert body["messages"] == [{"role": "system", "content": "Reply in json."},
                                {"role": "user", "content": "Say ok."}]
    assert body["response_format"] == {"type": "json_object"}
    assert body["max_tokens"] == 4096
    assert body["temperature"] == 0.0
    assert "reasoning_effort" not in body


def test_request_max_output_tokens_overrides_the_setting():
    transport = Transport()
    make_provider(transport).complete(ChatRequest(messages=REQUEST.messages, max_output_tokens=77))
    assert transport.sent["max_tokens"] == 77


def test_json_mode_off_leaves_out_response_format():
    transport = Transport()
    make_provider(transport).complete(ChatRequest(messages=REQUEST.messages, json_mode=False))
    assert "response_format" not in transport.sent


@pytest.mark.parametrize(("thinking", "expected"), [
    ("disabled", {"type": "disabled"}),
    ("enabled", {"type": "enabled"}),
    ("provider_default", None),
])
def test_thinking_modes(thinking, expected):
    transport = Transport()
    make_provider(transport, LLMSettings(base_url=BASE_URL, thinking=thinking)).complete(REQUEST)
    assert transport.sent.get("thinking") == expected


def test_temperature_none_is_left_out_and_reasoning_effort_is_sent():
    transport = Transport()
    settings = LLMSettings(base_url=BASE_URL, temperature=None, reasoning_effort="max", thinking="enabled")
    make_provider(transport, settings).complete(REQUEST)
    assert "temperature" not in transport.sent
    assert transport.sent["reasoning_effort"] == "max"


def test_extra_body_is_merged_into_the_request():
    transport = Transport()
    settings = LLMSettings(base_url=BASE_URL, extra_body={"top_k": 5})
    make_provider(transport, settings).complete(REQUEST)
    assert transport.sent["top_k"] == 5
    assert transport.sent["thinking"] == {"type": "disabled"}


def test_settings_model_and_key_reach_the_wire():
    transport = Transport()
    make_provider(transport, LLMSettings(base_url=BASE_URL, model="other-model")).complete(REQUEST)
    assert transport.sent["model"] == "other-model"
    assert transport.requests[-1].headers["authorization"] == "Bearer test-key"


# Response mapping


def test_response_mapping_with_full_usage():
    usage = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18,
             "prompt_tokens_details": {"cached_tokens": 4},
             "completion_tokens_details": {"reasoning_tokens": 3}}
    transport = Transport(body=completion_body(usage=usage, reasoning="thinking..."))
    response = make_provider(transport).complete(REQUEST)
    assert response.content == '{"ok": true}'
    assert response.reasoning_content == "thinking..."
    assert response.finish_reason == "stop"
    assert response.usage == TokenUsage(input_tokens=11, output_tokens=7, cached_input_tokens=4,
                                        reasoning_tokens=3)
    assert response.model == "served-model"
    assert response.response_id == "resp-123"
    assert response.latency_seconds >= 0


def test_cached_tokens_absent_stays_none():
    usage = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}
    response = make_provider(Transport(body=completion_body(usage=usage))).complete(REQUEST)
    assert response.usage == TokenUsage(input_tokens=11, output_tokens=7)
    assert response.reasoning_content is None


def test_deepseek_cache_hit_field_is_the_fallback():
    usage = {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18,
             "prompt_cache_hit_tokens": 6, "prompt_cache_miss_tokens": 5}
    response = make_provider(Transport(body=completion_body(usage=usage))).complete(REQUEST)
    assert response.usage.cached_input_tokens == 6


def test_missing_usage_is_none():
    assert make_provider(Transport()).complete(REQUEST).usage is None


# Error mapping


@pytest.mark.parametrize(("status", "error"), [
    (401, ProviderConfigError),
    (403, ProviderConfigError),
    (400, ProviderRequestError),
    (404, ProviderRequestError),
    (422, ProviderRequestError),
    (408, ProviderUnavailable),
    (409, ProviderUnavailable),
    (429, ProviderUnavailable),
    (500, ProviderUnavailable),
    (503, ProviderUnavailable),
])
def test_status_codes_map_to_the_taxonomy_after_exactly_one_request(status, error):
    transport = Transport(status=status, body={"error": {"message": "server says no", "type": "x"}})
    with pytest.raises(error) as caught:
        make_provider(transport).complete(REQUEST)
    assert len(transport.requests) == 1
    assert caught.value.request_id == "unit-1"
    assert str(status) in str(caught.value)
    assert "server says no" in str(caught.value)
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None


def test_retries_follow_the_settings():
    transport = Transport(status=500, body={"error": {"message": "down"}})
    settings = LLMSettings(base_url=BASE_URL, max_retries=1)
    provider = make_provider(transport, settings)
    with pytest.raises(ProviderUnavailable):
        provider.complete(REQUEST)
    assert len(transport.requests) == 2


def test_connection_error_is_unavailable():
    transport = Transport(raises=lambda request: httpx2.ConnectError("refused", request=request))
    with pytest.raises(ProviderUnavailable, match="could not connect") as caught:
        make_provider(transport).complete(REQUEST)
    assert len(transport.requests) == 1
    assert caught.value.__context__ is None


def test_timeout_is_unavailable():
    transport = Transport(raises=lambda request: httpx2.ReadTimeout("slow", request=request))
    with pytest.raises(ProviderUnavailable, match="timed out"):
        make_provider(transport).complete(REQUEST)
    assert len(transport.requests) == 1


@pytest.mark.parametrize("content", ["", "   \n\t ", None])
def test_whitespace_content_is_empty_response_with_the_partial_reply(content):
    transport = Transport(body=completion_body(content=content))
    with pytest.raises(EmptyResponse) as caught:
        make_provider(transport).complete(REQUEST)
    assert caught.value.response is not None
    assert caught.value.response.finish_reason == "stop"
    assert caught.value.request_id == "unit-1"


def test_no_choices_is_empty_response():
    body = completion_body()
    body["choices"] = []
    with pytest.raises(EmptyResponse):
        make_provider(Transport(body=body)).complete(REQUEST)


def test_length_is_truncated_response_with_the_partial_reply():
    transport = Transport(body=completion_body(content='{"ok": tr', finish_reason="length"))
    with pytest.raises(TruncatedResponse) as caught:
        make_provider(transport).complete(REQUEST)
    assert caught.value.response.content == '{"ok": tr'


def test_length_wins_over_empty_content():
    transport = Transport(body=completion_body(content="", finish_reason="length"))
    with pytest.raises(TruncatedResponse):
        make_provider(transport).complete(REQUEST)


def test_content_filter_is_content_filtered():
    transport = Transport(body=completion_body(content="", finish_reason="content_filter"))
    with pytest.raises(ContentFiltered) as caught:
        make_provider(transport).complete(REQUEST)
    assert caught.value.response is not None


def test_errors_share_the_base_class():
    transport = Transport(status=400, body={"error": {"message": "bad"}})
    with pytest.raises(ProviderError):
        make_provider(transport).complete(REQUEST)


def test_long_server_messages_are_shortened():
    transport = Transport(status=400, body={"error": {"message": "x" * 5000}})
    with pytest.raises(ProviderRequestError) as caught:
        make_provider(transport).complete(REQUEST)
    assert len(str(caught.value)) < 700


@pytest.mark.parametrize(("content", "content_type"), [
    (b"not json", "application/json"),
    (b"<html>a login page</html>", "text/html"),
])
def test_malformed_success_bodies_raise_provider_error(content, content_type):
    def transport(request):
        return httpx2.Response(200, content=content, headers={"content-type": content_type})

    with pytest.raises(ProviderError) as caught:
        make_provider(transport).complete(REQUEST)
    assert caught.value.request_id == "unit-1"
    assert caught.value.__context__ is None
