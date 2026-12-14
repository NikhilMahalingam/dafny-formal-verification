"""Send one JSON-mode request to the configured LLM endpoint and report the reply.

Reads LLM_* variables from the environment, then from .env for any that are
unset. Exits 1 with a message when the key is missing or the call fails.
"""

import argparse
import json
from pathlib import Path

from dafny_agents.llm import (
    ChatMessage, ChatRequest, OpenAICompatibleProvider, ProviderError, load_settings, resolve_api_key,
)

SYSTEM_PROMPT = (
    "You are a connectivity check. Reply with a single json object and nothing else, "
    'exactly like this example: {"ok": true}'
)
USER_PROMPT = "Return the json object now."


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--env-file", type=Path, default=Path(".env"), metavar="PATH",
                        help="optional .env file read for unset variables (default: .env)")
    args = parser.parse_args(argv)

    try:
        settings = load_settings(dotenv=args.env_file)
        api_key = resolve_api_key(settings, dotenv=args.env_file)
        provider = OpenAICompatibleProvider(settings, api_key=api_key)
    except ProviderError as error:
        print(f"Configuration error: {error}")
        return 1

    print(f"Endpoint: {settings.base_url}")
    print(f"Model requested: {settings.model} (thinking: {settings.thinking})")
    request = ChatRequest(
        messages=(ChatMessage("system", SYSTEM_PROMPT), ChatMessage("user", USER_PROMPT)),
        json_mode=True, request_id="check_llm")
    try:
        response = provider.complete(request)
    except ProviderError as error:
        print(f"Call failed ({type(error).__name__}): {error}")
        return 1

    print(f"Model reported: {response.model}")
    print(f"Latency: {response.latency_seconds:.2f} s")
    print(f"Finish reason: {response.finish_reason}")
    if response.usage is None:
        print("Tokens: not reported")
    else:
        usage = response.usage
        print(f"Tokens: {usage.input_tokens} in ({usage.cached_input_tokens} cached), "
              f"{usage.output_tokens} out ({usage.reasoning_tokens} reasoning)")
    try:
        parsed = json.loads(response.content)
    except json.JSONDecodeError:
        print(f"Reply is not valid JSON: {response.content[:200]!r}")
        return 1
    print(f"Parsed reply: {json.dumps(parsed)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
