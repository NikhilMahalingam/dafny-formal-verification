"""Named model endpoints. A profile selects one URL, model and environment variable."""

import json
import os
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class ModelError(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    #Keep credentials and source code on the configured endpoint.
    def redirect_request(self, *args):
        return None


def load_profiles(path: Path, names: list[str]) -> dict:
    profiles = json.loads(path.read_text(encoding="utf-8"))
    if not names or len(names) != len(set(names)):
        raise ValueError("Select distinct model profiles")
    selected = {}
    for name in names:
        profile = profiles.get(name)
        if not profile or not profile.get("model") or not profile.get("url"):
            raise ValueError(f"Missing model or URL for {name}")
        url = urlsplit(profile["url"])
        local = url.hostname in {"localhost", "127.0.0.1", "::1"}
        if not url.hostname or not (url.scheme == "https" or local and url.scheme == "http"):
            raise ValueError("Use HTTPS or a local HTTP endpoint")
        if profile.get("api", "chat") not in {"chat", "messages", "responses"}:
            raise ValueError(f"Unsupported API for {name}")
        if "key_env" in profile and not os.getenv(profile["key_env"]):
            raise ValueError(f"Set {profile['key_env']} for {name}")
        selected[name] = profile
    return selected


def generate(profile: dict, prompt: str) -> str:
    api = profile.get("api", "chat")
    key = os.getenv(profile.get("key_env", ""), "")
    headers = {"Content-Type": "application/json"}
    data = {"model": profile["model"], **profile.get("options", {})}
    if api == "responses":
        data["input"] = prompt
    else:
        data["messages"] = [{"role": "user", "content": prompt}]
    if api == "messages":
        headers.update({"x-api-key": key, "anthropic-version": "2023-06-01"})
        data.setdefault("max_tokens", 2048)
    elif key:
        headers["Authorization"] = f"Bearer {key}"

    request = Request(profile["url"], json.dumps(data).encode(), headers)
    try:
        with build_opener(NoRedirect).open(request, timeout=120) as response:
            result = json.load(response)
        if api == "chat":
            text = result["choices"][0]["message"]["content"]
        else:
            parts = result["content"] if api == "messages" else [
                part for item in result["output"] for part in item.get("content", [])
            ]
            text = "".join(part["text"] for part in parts if part["type"] in {"text", "output_text"})
        if not isinstance(text, str) or not text.strip():
            raise ModelError("Empty response")
        return text.strip()
    except HTTPError as exc:
        raise ModelError(f"HTTP {exc.code}") from None
    except (OSError, URLError, KeyError, IndexError, ValueError, TypeError, AttributeError) as exc:
        raise ModelError(f"Endpoint error ({type(exc).__name__})") from None
