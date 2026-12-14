"""The agent protocol and a base class that makes one model call per proposal."""

import json
import re
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from time import perf_counter
from typing import ClassVar, Generic, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from ..llm.errors import (
    ContentFiltered,
    EmptyResponse,
    ProviderConfigError,
    ProviderError,
    ProviderRequestError,
    ProviderUnavailable,
    TruncatedResponse,
)
from ..llm.types import ChatMessage, ChatRequest, ChatResponse, LLMProvider, TokenUsage
from .messages import AgentInput
from .prompting import PROMPTING_VERSION

R = TypeVar("R", bound=BaseModel)
R_co = TypeVar("R_co", bound=BaseModel, covariant=True)

MAX_REPORTED_ERRORS = 5
_LOCATION_MAX_CHARS = 60
_MESSAGE_MAX_CHARS = 160
_REPLY_FENCE = re.compile(r"\A```[A-Za-z0-9_+-]*[ \t]*\r?\n(.*?)\r?\n?```\Z", re.DOTALL)


class AgentStatus(StrEnum):
    PROPOSED = "proposed"  # parsed and schema-valid
    MALFORMED = "malformed"  # JSON invalid or schema mismatch (message kept for feedback)
    EMPTY = "empty"  # EmptyResponse / TruncatedResponse / ContentFiltered
    PROVIDER_UNAVAILABLE = "provider_unavailable"  # transient; the orchestrator may back off
    PROVIDER_REJECTED = "provider_rejected"  # our request is wrong; permanent


@dataclass(frozen=True)
class CallSummary:
    """Metadata of one model call. Never holds request or response bodies."""

    request_id: str | None
    model: str | None  # as reported by the server; None if no response arrived
    usage: TokenUsage | None  # None if the server sent none
    latency_seconds: float
    finish_reason: str | None
    response_id: str | None
    error_type: str | None  # exception class name, e.g. "ProviderUnavailable"


@dataclass(frozen=True)
class AgentResult(Generic[R]):
    agent: str  # "translator" | "prover" | "corrector"
    status: AgentStatus
    response: R | None
    error: str | None  # safe to show to the model as feedback
    call: CallSummary
    prompt_version: str  # "<agent>-<n>+<PROMPTING_VERSION>"


class Agent(Protocol[R_co]):
    name: str

    def propose(self, task: AgentInput, *, request_id: str | None = None) -> "AgentResult[R_co]": ...


class ResponseParseError(ValueError):
    """The reply was not usable. The message is short and safe to show to the model."""


_EMPTY_ERRORS: tuple[tuple[type[Exception], str], ...] = (
    (EmptyResponse, "The previous reply was empty. Reply with one json object."),
    (TruncatedResponse,
     "The previous reply was cut off at the output limit. Reply with a shorter json object."),
    (ContentFiltered, "The previous reply was blocked by the content filter."),
)


def _short(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _validation_message(error: ValidationError) -> str:
    details = error.errors(include_input=False, include_url=False, include_context=False)
    parts = []
    for item in details[:MAX_REPORTED_ERRORS]:
        location = ".".join(str(part) for part in item["loc"]) or "reply"
        parts.append(f"{_short(location, _LOCATION_MAX_CHARS)}: {_short(item['msg'], _MESSAGE_MAX_CHARS)}")
    if len(details) > MAX_REPORTED_ERRORS:
        parts.append(f"and {len(details) - MAX_REPORTED_ERRORS} more problems")
    return "The reply does not match the json example: " + "; ".join(parts) + "."


def parse_response(content: str, model: type[R]) -> R:
    """Strip one surrounding Markdown fence, parse JSON and validate it against ``model``.

    The model's validators strip a fence inside ``program`` and reject programs over 32 KB.
    Raises ``ResponseParseError`` with a short message that never echoes the payload.
    """
    text = content.strip()
    fenced = _REPLY_FENCE.match(text)
    if fenced:
        text = fenced[1].strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ResponseParseError(
            f"The reply is not valid json: {exc.msg} at line {exc.lineno} column {exc.colno}."
        ) from None
    except (ValueError, RecursionError):
        raise ResponseParseError("The reply is not valid json.") from None
    if not isinstance(data, dict):
        raise ResponseParseError("The reply must be one json object, not a list or a bare value.")
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        raise ResponseParseError(_validation_message(exc)) from None
    except RecursionError:
        raise ResponseParseError("The reply is nested too deeply.") from None


def _summary(request: ChatRequest, response: ChatResponse | None, latency: float,
             error: Exception | None = None) -> CallSummary:
    return CallSummary(
        request_id=request.request_id,
        model=response.model if response else None,
        usage=response.usage if response else None,
        latency_seconds=response.latency_seconds if response else latency,
        finish_reason=response.finish_reason if response else None,
        response_id=response.response_id if response else None,
        error_type=type(error).__name__ if error is not None else None,
    )


class BaseAgent(ABC, Generic[R]):
    """Builds messages, makes exactly one ``provider.complete`` call and parses the reply.

    Subclasses set ``name``, ``PROMPT_VERSION`` and ``response_model`` and implement
    ``build_messages``. ``ProviderConfigError`` and any non-provider exception propagate; a bare
    ``ProviderError`` (e.g. a 200 reply that is not a chat completion) maps to ``PROVIDER_UNAVAILABLE``.
    """

    name: ClassVar[str]
    PROMPT_VERSION: ClassVar[str]
    response_model: ClassVar[type[BaseModel]]

    def __init__(self, provider: LLMProvider, *, max_output_tokens: int | None = None) -> None:
        self.provider = provider
        self.max_output_tokens = max_output_tokens  # None -> the provider settings' default

    @property
    def prompt_version(self) -> str:
        return f"{self.PROMPT_VERSION}+{PROMPTING_VERSION}"

    @abstractmethod
    def build_messages(self, task: AgentInput) -> Sequence[ChatMessage]: ...

    def parse_response(self, content: str) -> R:
        return parse_response(content, self.response_model)  # type: ignore[return-value]

    def _result(self, status: AgentStatus, call: CallSummary, *, response: R | None = None,
                error: str | None = None) -> AgentResult[R]:
        return AgentResult(self.name, status, response, error, call, self.prompt_version)

    def propose(self, task: AgentInput, *, request_id: str | None = None) -> AgentResult[R]:
        request = ChatRequest(
            messages=tuple(self.build_messages(task)),
            json_mode=True,
            max_output_tokens=self.max_output_tokens,
            request_id=request_id,
        )
        started = perf_counter()
        try:
            response = self.provider.complete(request)
        except (EmptyResponse, TruncatedResponse, ContentFiltered) as exc:
            call = _summary(request, exc.response, perf_counter() - started, exc)
            return self._result(AgentStatus.EMPTY, call, error=next(
                text for kind, text in _EMPTY_ERRORS if isinstance(exc, kind)))
        except ProviderRequestError as exc:
            call = _summary(request, exc.response, perf_counter() - started, exc)
            return self._result(AgentStatus.PROVIDER_REJECTED, call,
                                error="The model provider rejected the request.")
        except ProviderConfigError:
            raise
        except ProviderError as exc:  # ProviderUnavailable, or an unclassified provider failure
            call = _summary(request, exc.response, perf_counter() - started, exc)
            return self._result(AgentStatus.PROVIDER_UNAVAILABLE, call,
                                error="The model provider was unavailable.")

        call = _summary(request, response, perf_counter() - started)
        try:
            parsed = self.parse_response(response.content)
        except ResponseParseError as exc:
            return self._result(AgentStatus.MALFORMED, call, error=str(exc))
        return self._result(AgentStatus.PROPOSED, call, response=parsed)
