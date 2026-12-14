"""LLM provider layer: a small protocol over OpenAI-compatible endpoints."""

from .config import LLMSettings, load_settings, resolve_api_key
from .errors import (
    ContentFiltered, EmptyResponse, ProviderConfigError, ProviderError, ProviderRequestError,
    ProviderUnavailable, TruncatedResponse,
)
from .openai_compatible import OpenAICompatibleProvider
from .testing import FakeProvider
from .transcript import CallRecord, RecordingProvider, read_records
from .types import ChatMessage, ChatRequest, ChatResponse, LLMProvider, TokenUsage

__all__ = [
    "CallRecord", "ChatMessage", "ChatRequest", "ChatResponse", "ContentFiltered", "EmptyResponse",
    "FakeProvider", "LLMProvider", "LLMSettings", "OpenAICompatibleProvider", "ProviderConfigError",
    "ProviderError", "ProviderRequestError", "ProviderUnavailable", "RecordingProvider", "TokenUsage",
    "TruncatedResponse", "load_settings", "read_records", "resolve_api_key",
]
