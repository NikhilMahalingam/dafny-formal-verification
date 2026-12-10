"""Provider-neutral request and response types for chat completions."""

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, Protocol

if TYPE_CHECKING:
    from .config import LLMSettings


@dataclass(frozen=True)
class ChatMessage:
    role: Literal["system", "user", "assistant"]
    content: str


@dataclass(frozen=True)
class ChatRequest:
    messages: tuple[ChatMessage, ...]
    json_mode: bool = True
    max_output_tokens: int | None = None  # None -> the settings' default
    request_id: str | None = None  # caller label, echoed into the transcript


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int
    output_tokens: int
    cached_input_tokens: int | None = None
    reasoning_tokens: int | None = None


@dataclass(frozen=True)
class ChatResponse:
    content: str
    reasoning_content: str | None
    finish_reason: str
    usage: TokenUsage | None
    model: str  # as reported by the server
    response_id: str | None
    latency_seconds: float


class LLMProvider(Protocol):
    """One ``complete`` call is exactly one outbound request."""

    @property
    def settings(self) -> "LLMSettings": ...

    def complete(self, request: ChatRequest) -> ChatResponse: ...
