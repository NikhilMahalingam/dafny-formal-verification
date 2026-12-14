"""Provider for any OpenAI-compatible Chat Completions endpoint, on the official ``openai`` SDK."""

import time
from collections.abc import Mapping

import openai

from .config import LLMSettings, resolve_api_key
from .errors import (
    ContentFiltered, EmptyResponse, ProviderConfigError, ProviderError, ProviderRequestError,
    ProviderUnavailable, TruncatedResponse,
)
from .types import ChatRequest, ChatResponse, TokenUsage

_REDACTED = "[REDACTED]"
_MAX_DETAIL = 500
_UNAVAILABLE_STATUSES = frozenset({408, 409, 429})


class OpenAICompatibleProvider:
    """One ``complete`` call is one HTTP request; SDK retries follow ``settings.max_retries``.

    The key comes from ``api_key`` or, when absent, from the variable named by
    ``settings.api_key_env``. A missing key raises ``ProviderConfigError`` here,
    at construction. An injected ``client`` (tests) gets the settings' timeout
    and retry count applied too, so the recorded settings are the ones used.
    """

    def __init__(self, settings: LLMSettings, *, api_key: str | None = None,
                 client: "openai.OpenAI | None" = None) -> None:
        self._settings = settings
        if client is None:
            key = api_key if api_key else resolve_api_key(settings)
            client = openai.OpenAI(base_url=settings.base_url, api_key=key)
        self._client = client.with_options(
            timeout=settings.timeout_seconds, max_retries=settings.max_retries)

    def __repr__(self) -> str:
        settings = self._settings
        return f"OpenAICompatibleProvider(base_url={settings.base_url!r}, model={settings.model!r})"

    @property
    def settings(self) -> LLMSettings:
        return self._settings

    def complete(self, request: ChatRequest) -> ChatResponse:
        started = time.perf_counter()
        error: ProviderError | None = None
        try:
            completion = self._client.chat.completions.create(**self.request_arguments(request))
        except openai.APIStatusError as exc:
            error = self._status_error(exc, request)
        except openai.APITimeoutError:
            error = ProviderUnavailable(
                f"request to {self._settings.base_url} timed out", request_id=request.request_id)
        except openai.APIConnectionError:
            error = ProviderUnavailable(
                f"could not connect to {self._settings.base_url}", request_id=request.request_id)
        except openai.OpenAIError as exc:
            error = ProviderError(
                f"{type(exc).__name__} from {self._settings.base_url}: {self._redact(str(exc))}",
                request_id=request.request_id)
        except Exception as exc:  # e.g. a 200 whose body is not valid JSON
            error = ProviderError(
                f"unreadable response from {self._settings.base_url} ({type(exc).__name__})",
                request_id=request.request_id)
        else:
            if not hasattr(completion, "choices"):  # the SDK hands back raw text for non-JSON bodies
                error = ProviderError(
                    f"response from {self._settings.base_url} is not a chat completion",
                    request_id=request.request_id)
        if error is not None:
            # Raised outside the except blocks so neither __cause__ nor __context__ holds SDK state.
            raise error
        response = self._to_response(completion, time.perf_counter() - started)
        self._check_response(response, request)
        return response

    def request_arguments(self, request: ChatRequest) -> dict[str, object]:
        """The keyword arguments passed to ``chat.completions.create`` for ``request``."""
        settings = self._settings
        max_tokens = (request.max_output_tokens if request.max_output_tokens is not None
                      else settings.max_output_tokens)
        arguments: dict[str, object] = {
            "model": settings.model,
            "messages": [{"role": message.role, "content": message.content}
                         for message in request.messages],
            "max_tokens": max_tokens,
        }
        if settings.temperature is not None:
            arguments["temperature"] = settings.temperature
        if settings.reasoning_effort is not None:
            arguments["reasoning_effort"] = settings.reasoning_effort
        if request.json_mode:
            arguments["response_format"] = {"type": "json_object"}
        extra_body: dict[str, object] = {}
        if settings.thinking != "provider_default":
            extra_body["thinking"] = {"type": settings.thinking}
        extra_body.update(settings.extra_body)  # the escape hatch wins over the thinking field
        if extra_body:
            arguments["extra_body"] = extra_body
        return arguments

    def _status_error(self, exc: openai.APIStatusError, request: ChatRequest) -> ProviderError:
        status = exc.status_code
        detail = self._server_detail(exc)
        message = f"HTTP {status} from {self._settings.base_url}" + (f": {detail}" if detail else "")
        if status in (401, 403):
            cls: type[ProviderError] = ProviderConfigError
        elif status in _UNAVAILABLE_STATUSES or status >= 500:
            cls = ProviderUnavailable
        else:
            cls = ProviderRequestError
        return cls(message, request_id=request.request_id)

    def _server_detail(self, exc: openai.APIStatusError) -> str:
        body = exc.body
        if isinstance(body, Mapping) and isinstance(body.get("message"), str):
            text = body["message"]
        elif isinstance(body, str):
            text = body
        else:
            text = ""
        text = self._redact(" ".join(text.split()))
        return text if len(text) <= _MAX_DETAIL else text[:_MAX_DETAIL] + "..."

    def _redact(self, text: str) -> str:
        key = getattr(self._client, "api_key", None)
        if isinstance(key, str) and key:
            text = text.replace(key, _REDACTED)
        return text

    def _to_response(self, completion: object, latency: float) -> ChatResponse:
        choices = getattr(completion, "choices", None) or []
        content, reasoning, finish_reason = "", None, ""
        if choices:
            choice = choices[0]
            message = getattr(choice, "message", None)
            content = getattr(message, "content", None) or ""
            extra = getattr(message, "model_extra", None) or {}
            reasoning = extra.get("reasoning_content")
            if not isinstance(reasoning, str):
                reasoning = None
            finish_reason = getattr(choice, "finish_reason", None) or ""
        return ChatResponse(
            content=content,
            reasoning_content=reasoning,
            finish_reason=str(finish_reason),
            usage=_usage(getattr(completion, "usage", None)),
            model=str(getattr(completion, "model", None) or self._settings.model),
            response_id=getattr(completion, "id", None),
            latency_seconds=latency,
        )

    def _check_response(self, response: ChatResponse, request: ChatRequest) -> None:
        label = request.request_id
        if response.finish_reason == "length":
            raise TruncatedResponse("reply cut off at the output token limit (finish_reason=length)",
                                    request_id=label, response=response)
        if response.finish_reason == "content_filter":
            raise ContentFiltered("reply withheld by the provider's content filter",
                                  request_id=label, response=response)
        if not response.content.strip():
            raise EmptyResponse(f"empty or whitespace-only reply (finish_reason={response.finish_reason})",
                                request_id=label, response=response)


def _usage(usage: object) -> TokenUsage | None:
    if usage is None:
        return None
    prompt_details = getattr(usage, "prompt_tokens_details", None)
    cached = getattr(prompt_details, "cached_tokens", None)
    if cached is None:
        # DeepSeek reports cache hits as a non-standard top-level usage field.
        cached = (getattr(usage, "model_extra", None) or {}).get("prompt_cache_hit_tokens")
    completion_details = getattr(usage, "completion_tokens_details", None)
    reasoning = getattr(completion_details, "reasoning_tokens", None)
    return TokenUsage(
        input_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
        output_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
        cached_input_tokens=cached if isinstance(cached, int) else None,
        reasoning_tokens=reasoning if isinstance(reasoning, int) else None,
    )
