import json
from datetime import datetime

import httpx2
import openai
import pytest

from dafny_agents.llm import (
    CallRecord, ChatMessage, ChatRequest, ChatResponse, EmptyResponse, FakeProvider, LLMSettings,
    OpenAICompatibleProvider, ProviderConfigError, ProviderError, ProviderRequestError,
    ProviderUnavailable, RecordingProvider, TokenUsage, TruncatedResponse, read_records,
)


SENTINEL = "sk-SENTINEL-0123456789abcdef"
BASE_URL = "https://llm.example.test/v1"


def request(text="Reply in json: Ω ✓", request_id="call-1"):
    return ChatRequest(messages=(ChatMessage("system", "sys"), ChatMessage("user", text)),
                       request_id=request_id)


def test_success_is_recorded_as_one_utf8_jsonl_line(tmp_path):
    path = tmp_path / "runs" / "transcript.jsonl"
    scripted = ChatResponse(content='{"ok": "✓"}', reasoning_content=None, finish_reason="stop",
                            usage=TokenUsage(3, 2, cached_input_tokens=1), model="m",
                            response_id="r", latency_seconds=0.25)
    provider = RecordingProvider(FakeProvider([scripted]), path)
    assert provider.complete(request()) is scripted

    raw = path.read_bytes().decode("utf-8")
    assert raw.endswith("\n") and raw.count("\n") == 1
    assert "✓" in raw and "Ω" in raw
    [record] = read_records(path)
    assert record.request_id == "call-1"
    assert record.messages == [{"role": "system", "content": "sys"},
                               {"role": "user", "content": "Reply in json: Ω ✓"}]
    assert record.response["content"] == '{"ok": "✓"}'
    assert record.response["usage"] == {"input_tokens": 3, "output_tokens": 2,
                                        "cached_input_tokens": 1, "reasoning_tokens": None}
    assert record.error is None
    assert record.settings["model"] == "fake-model"
    assert record.settings["api_key_env"] == "LLM_API_KEY"
    assert record.latency_seconds is not None and record.latency_seconds >= 0
    assert datetime.fromisoformat(record.started_at).utcoffset().total_seconds() == 0


def test_failure_is_recorded_then_reraised(tmp_path):
    path = tmp_path / "t.jsonl"
    error = ProviderUnavailable("HTTP 429 from somewhere", request_id="call-1")
    provider = RecordingProvider(FakeProvider([error]), path)
    with pytest.raises(ProviderUnavailable) as caught:
        provider.complete(request())
    assert caught.value is error
    [record] = read_records(path)
    assert record.response is None
    assert record.error == {"type": "ProviderUnavailable", "message": "HTTP 429 from somewhere"}


def test_failure_with_a_partial_reply_keeps_it(tmp_path):
    partial = ChatResponse(content='{"a": ', reasoning_content=None, finish_reason="length",
                           usage=None, model="m", response_id=None, latency_seconds=0.1)
    path = tmp_path / "t.jsonl"
    provider = RecordingProvider(
        FakeProvider([TruncatedResponse("cut", request_id="call-1", response=partial)]), path)
    with pytest.raises(TruncatedResponse):
        provider.complete(request())
    [record] = read_records(path)
    assert record.error["type"] == "TruncatedResponse"
    assert record.response["content"] == '{"a": '


def test_records_append_across_calls(tmp_path):
    path = tmp_path / "t.jsonl"
    provider = RecordingProvider(FakeProvider(["a", "b"]), path)
    provider.complete(request(request_id="one"))
    provider.complete(request(request_id="two"))
    assert [record.request_id for record in read_records(path)] == ["one", "two"]


def test_settings_delegate_to_the_inner_provider(tmp_path):
    settings = LLMSettings(model="x", extra_body={"k": [1]})
    provider = RecordingProvider(FakeProvider(["a"], settings=settings), tmp_path / "t.jsonl")
    assert provider.settings is settings
    provider.complete(request())
    [record] = read_records(tmp_path / "t.jsonl")
    assert record.settings["extra_body"] == {"k": [1]}


def test_call_record_round_trips_through_json():
    record = CallRecord(request_id=None, settings={}, messages=[], response=None,
                        error={"type": "E", "message": "m"}, started_at="2026-12-09T00:00:00+00:00",
                        latency_seconds=None)
    assert CallRecord(**json.loads(record.to_json())) == record


# Redaction (plan test 5)


def _completion(content, finish_reason="stop"):
    return {"id": "r", "object": "chat.completion", "created": 1, "model": "m",
            "choices": [{"index": 0, "finish_reason": finish_reason,
                         "message": {"role": "assistant", "content": content}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}}


def _echoing_server(request: httpx2.Request) -> httpx2.Response:
    """A hostile server that echoes the bearer token back in its error messages."""
    token = request.headers["authorization"].removeprefix("Bearer ")
    user = json.loads(request.content)["messages"][-1]["content"]
    if user == "ok":
        return httpx2.Response(200, json=_completion('{"ok": true}'))
    if user == "blank":
        return httpx2.Response(200, json=_completion("   "))
    if user == "connect":
        raise httpx2.ConnectError(f"cannot reach with {token}", request=request)
    status = {"401": 401, "400": 400, "429": 429, "500": 500}[user]
    return httpx2.Response(status, json={"error": {"message": f"Incorrect API key provided: {token}"}})


def test_key_never_appears_in_records_errors_or_reprs(tmp_path, monkeypatch):
    env_name = "DAFNY_AGENTS_TEST_SENTINEL_KEY"
    monkeypatch.setenv(env_name, SENTINEL)
    settings = LLMSettings(base_url=BASE_URL, api_key_env=env_name)
    client = openai.OpenAI(base_url=BASE_URL, api_key=SENTINEL,
                           http_client=httpx2.Client(transport=httpx2.MockTransport(_echoing_server)))
    inner = OpenAICompatibleProvider(settings, client=client)
    path = tmp_path / "transcript.jsonl"
    provider = RecordingProvider(inner, path)

    texts = [repr(inner), repr(provider), repr(settings), str(settings)]
    provider.complete(request("ok"))
    expected = {"blank": EmptyResponse, "connect": ProviderUnavailable, "401": ProviderConfigError,
                "400": ProviderRequestError, "429": ProviderUnavailable, "500": ProviderUnavailable}
    for text, error_type in expected.items():
        with pytest.raises(ProviderError) as caught:
            provider.complete(request(text))
        assert type(caught.value) is error_type
        error = caught.value
        texts += [str(error), repr(error), repr(error.response), repr(error.__cause__),
                  repr(error.__context__), repr(vars(error))]

    record_text = path.read_text(encoding="utf-8")
    assert len(read_records(path)) == 7
    assert "[REDACTED]" in record_text  # the hostile echoes were scrubbed, not merely absent
    for text in texts + [record_text]:
        assert SENTINEL not in text
