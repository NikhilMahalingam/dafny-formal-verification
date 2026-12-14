"""Error taxonomy for LLM providers. Messages never contain the API key."""

from .types import ChatResponse


class ProviderError(RuntimeError):
    """Base class. Carries the caller's request label, never credentials."""

    def __init__(self, message: str, *, request_id: str | None = None,
                 response: ChatResponse | None = None) -> None:
        super().__init__(message)
        self.request_id = request_id
        self.response = response


class ProviderConfigError(ProviderError):
    """Missing key, bad URL or environment value, 401/403. Do not retry."""


class ProviderUnavailable(ProviderError):
    """Connection error, timeout, 429 or 5xx. The orchestrator may back off."""


class ProviderRequestError(ProviderError):
    """400/422 and similar: the request itself is wrong. Do not retry."""


class EmptyResponse(ProviderError):
    """Whitespace-only content (DeepSeek JSON-mode quirk). Keeps the partial response."""


class TruncatedResponse(ProviderError):
    """finish_reason == "length". Keeps the partial response."""


class ContentFiltered(ProviderError):
    """finish_reason == "content_filter". Keeps the partial response."""
