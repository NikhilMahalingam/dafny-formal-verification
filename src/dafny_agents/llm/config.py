"""Model and endpoint settings. Holds the name of the key variable, never the key."""

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from dotenv import dotenv_values

from .errors import ProviderConfigError

Thinking = Literal["enabled", "disabled", "provider_default"]


@dataclass(frozen=True)
class LLMSettings:
    base_url: str = "https://api.deepseek.com"
    model: str = "deepseek-flash"
    api_key_env: str = "LLM_API_KEY"  # name of the variable, never the key
    thinking: Thinking = "disabled"
    reasoning_effort: str | None = None
    temperature: float | None = 0.0  # ignored by DeepSeek in thinking mode
    max_output_tokens: int = 4096
    timeout_seconds: float = 120
    max_retries: int = 0  # one complete() = one HTTP request; the orchestrator owns retries
    extra_body: Mapping[str, object] = field(default_factory=dict)  # vendor options escape hatch


_THINKING_VALUES = ("enabled", "disabled", "provider_default")


def _merged_values(env: Mapping[str, str] | None, dotenv: Path | None) -> dict[str, str]:
    """Real variables first, then ``.env`` values for names that are unset. Empty counts as unset."""
    real = os.environ if env is None else env
    file_values: dict[str, str | None] = {}
    if dotenv is not None and Path(dotenv).is_file():
        file_values = dotenv_values(dotenv, interpolate=False, encoding="utf-8")
    merged: dict[str, str] = {}
    for name, value in file_values.items():
        if value is not None and value.strip():
            merged[name] = value.strip()
    for name, value in real.items():
        if value is not None and value.strip():
            merged[name] = value.strip()
    return merged


def _invalid(name: str, expectation: str) -> ProviderConfigError:
    return ProviderConfigError(f"{name} must be {expectation}")


def _parse_float(name: str, raw: str, *, positive: bool) -> float:
    try:
        value = float(raw)
    except ValueError:
        value = math.nan
    if not math.isfinite(value) or value < 0 or (positive and value == 0):
        raise _invalid(name, "a positive number" if positive else "a non-negative number")
    return value


def _parse_int(name: str, raw: str, *, positive: bool) -> int:
    try:
        value = int(raw)
    except ValueError:
        value = -1
    if value < 0 or (positive and value == 0):
        raise _invalid(name, "a positive integer" if positive else "a non-negative integer")
    return value


def _parse_base_url(name: str, raw: str) -> str:
    parts = urlsplit(raw)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise _invalid(name, "a URL with an http or https scheme and a host")
    return raw


def load_settings(env: Mapping[str, str] | None = None, dotenv: Path | None = None) -> LLMSettings:
    """Build settings from ``LLM_*`` variables.

    ``env`` defaults to ``os.environ``. ``dotenv`` names an optional ``.env``
    file; ``None`` reads no file. A ``.env`` value never overrides a real
    variable, and the process environment is never modified. Invalid values
    raise ``ProviderConfigError`` naming the variable, never its value.
    """
    values = _merged_values(env, dotenv)
    defaults = LLMSettings()
    changes: dict[str, object] = {}
    if "LLM_BASE_URL" in values:
        changes["base_url"] = _parse_base_url("LLM_BASE_URL", values["LLM_BASE_URL"])
    if "LLM_MODEL" in values:
        changes["model"] = values["LLM_MODEL"]
    if "LLM_THINKING" in values:
        thinking = values["LLM_THINKING"].lower()
        if thinking not in _THINKING_VALUES:
            raise _invalid("LLM_THINKING", "one of " + ", ".join(_THINKING_VALUES))
        changes["thinking"] = thinking
    if "LLM_REASONING_EFFORT" in values:
        changes["reasoning_effort"] = values["LLM_REASONING_EFFORT"]
    if "LLM_TEMPERATURE" in values:
        raw = values["LLM_TEMPERATURE"]
        changes["temperature"] = (
            None if raw.lower() == "none" else _parse_float("LLM_TEMPERATURE", raw, positive=False))
    if "LLM_MAX_OUTPUT_TOKENS" in values:
        changes["max_output_tokens"] = _parse_int(
            "LLM_MAX_OUTPUT_TOKENS", values["LLM_MAX_OUTPUT_TOKENS"], positive=True)
    if "LLM_TIMEOUT_SECONDS" in values:
        changes["timeout_seconds"] = _parse_float(
            "LLM_TIMEOUT_SECONDS", values["LLM_TIMEOUT_SECONDS"], positive=True)
    if "LLM_MAX_RETRIES" in values:
        changes["max_retries"] = _parse_int("LLM_MAX_RETRIES", values["LLM_MAX_RETRIES"], positive=False)
    return replace(defaults, **changes)


def resolve_api_key(settings: LLMSettings, env: Mapping[str, str] | None = None,
                    dotenv: Path | None = None) -> str:
    """Return the key from ``settings.api_key_env``: the environment first, then ``.env``.

    Raises ``ProviderConfigError`` naming the variable when it is unset or empty.
    """
    key = _merged_values(env, dotenv).get(settings.api_key_env)
    if not key:
        raise ProviderConfigError(f"API key variable {settings.api_key_env} is not set")
    return key
