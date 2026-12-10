import json
import os

import pytest

from dafny_agents.llm import ChatMessage, ChatRequest, OpenAICompatibleProvider, load_settings


pytestmark = [
    pytest.mark.llm_live,
    pytest.mark.skipif(not os.environ.get("LLM_API_KEY"), reason="LLM_API_KEY is not set"),
]


def test_json_round_trip_against_the_configured_endpoint():
    settings = load_settings()
    provider = OpenAICompatibleProvider(settings)
    request = ChatRequest(
        messages=(
            ChatMessage("system", 'Reply with one json object exactly like this example: {"ok": true}'),
            ChatMessage("user", "Return the json object now."),
        ),
        request_id="llm_live",
    )
    response = provider.complete(request)
    assert isinstance(json.loads(response.content), dict)
    assert response.usage is not None
    assert response.usage.input_tokens > 0
    assert response.usage.output_tokens > 0
