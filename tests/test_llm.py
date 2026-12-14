import io
import json
from urllib.error import HTTPError

import pytest

from dafny_agents import llm


@pytest.mark.parametrize("api,body", [
    ("chat", {"choices": [{"message": {"content": "{}"}}]}),
    ("messages", {"content": [{"type": "thinking"}, {"type": "text", "text": "{}"}]}),
    ("responses", {"output": [{"type": "reasoning"}, {"content": [{"type": "output_text", "text": "{}"}]}]}),
])
def test_endpoint_formats(api, body, monkeypatch):
    class Client:
        def open(self, request, timeout):
            payload = json.loads(request.data)
            assert payload["model"] == "test" and payload["temperature"] == 0.5
            if api == "responses":
                assert payload["input"] == "hello"
            else:
                assert payload["messages"] == [{"role": "user", "content": "hello"}]
            if api == "messages":
                assert request.get_header("X-api-key") == "secret"
            else:
                assert request.get_header("Authorization") == "Bearer secret"
            return io.BytesIO(json.dumps(body).encode())

    monkeypatch.setenv("TEST_KEY", "secret")
    monkeypatch.setattr(llm, "build_opener", lambda _: Client())
    profile = dict(api=api, url="https://example.org", key_env="TEST_KEY", model="test",
                   options={"temperature": 0.5})
    assert llm.generate(profile, "hello") == "{}"


def test_no_key_leak(monkeypatch):
    class Client:
        def open(self, request, timeout):
            raise HTTPError(request.full_url, 401, "secret", {}, None)

    monkeypatch.setattr(llm, "build_opener", lambda _: Client())
    with pytest.raises(llm.ModelError, match="^HTTP 401$"):
        llm.generate(dict(url="https://example.org", model="test"), "hello")


def test_profile_validation(tmp_path, monkeypatch):
    monkeypatch.delenv("MISSING_TEST_KEY", raising=False)
    path = tmp_path / "profiles.json"
    path.write_text(json.dumps({
        "local": dict(url="http://localhost:11434/test", model="test"),
        "cloud": dict(url="https://example.org", model="test", key_env="MISSING_TEST_KEY"),
    }))
    assert set(llm.load_profiles(path, ["local"])) == {"local"}
    with pytest.raises(ValueError, match="MISSING_TEST_KEY"):
        llm.load_profiles(path, ["local", "cloud"])
    with pytest.raises(ValueError, match="distinct"):
        llm.load_profiles(path, ["local", "local"])
