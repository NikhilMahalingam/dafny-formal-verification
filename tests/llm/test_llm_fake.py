import pytest

from dafny_agents.llm import (
    ChatMessage, ChatRequest, ChatResponse, FakeProvider, LLMProvider, LLMSettings, ProviderUnavailable,
)


def request(text, request_id=None):
    return ChatRequest(messages=(ChatMessage("user", text),), request_id=request_id)


def test_scripted_string_becomes_a_stop_response():
    provider = FakeProvider(['{"ok": true}'])
    response = provider.complete(request("hi"))
    assert response.content == '{"ok": true}'
    assert response.finish_reason == "stop"
    assert response.model == "fake-model"
    assert response.usage is None


def test_scripted_response_is_returned_as_is():
    scripted = ChatResponse(content="x", reasoning_content="r", finish_reason="stop", usage=None,
                            model="m", response_id="id", latency_seconds=1.5)
    assert FakeProvider([scripted]).complete(request("hi")) is scripted


def test_scripted_exception_is_raised():
    error = ProviderUnavailable("down", request_id="a")
    provider = FakeProvider([error, "after"])
    with pytest.raises(ProviderUnavailable) as caught:
        provider.complete(request("first"))
    assert caught.value is error
    assert provider.complete(request("second")).content == "after"


def test_requests_are_captured_in_order():
    provider = FakeProvider(["a", "b"])
    first, second = request("one", "r1"), request("two", "r2")
    provider.complete(first)
    provider.complete(second)
    assert provider.requests == [first, second]
    assert provider.remaining == 0


def test_exhausted_script_fails_loudly():
    provider = FakeProvider(["only"])
    provider.complete(request("one"))
    with pytest.raises(AssertionError, match="exhausted after 1 call"):
        provider.complete(request("two"))
    assert len(provider.requests) == 2


def test_settings_default_and_override():
    assert FakeProvider([]).settings.model == "fake-model"
    settings = LLMSettings(model="custom")
    provider = FakeProvider(["x"], settings=settings)
    assert provider.settings is settings
    assert provider.complete(request("hi")).model == "custom"


def test_satisfies_the_provider_protocol():
    def use(provider: LLMProvider) -> str:
        return provider.complete(request("hi")).content

    assert use(FakeProvider(["ok"])) == "ok"
