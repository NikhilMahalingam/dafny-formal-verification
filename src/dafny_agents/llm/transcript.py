"""JSONL transcripts of model calls. The only place model traffic is written to disk."""

import json
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from os import PathLike
from pathlib import Path

from .config import LLMSettings
from .types import ChatRequest, ChatResponse, LLMProvider


@dataclass(frozen=True)
class CallRecord:
    request_id: str | None
    settings: dict  # LLMSettings as a dict: api_key_env holds the variable name, never the key
    messages: list[dict]
    response: dict | None  # ChatResponse as a dict; also the partial response of a failed call
    error: dict | None  # {"type": ..., "message": ...}
    started_at: str  # ISO-8601 UTC
    latency_seconds: float | None

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, default=str)


def settings_dict(settings: LLMSettings) -> dict:
    """``settings`` as plain JSON-ready data (``extra_body`` copied to a dict)."""
    values = {name: getattr(settings, name) for name in settings.__dataclass_fields__}
    values["extra_body"] = dict(settings.extra_body)
    return values


def response_dict(response: ChatResponse) -> dict:
    return asdict(response)


def read_records(path: str | PathLike[str]) -> list[CallRecord]:
    """Load every record from a JSONL transcript."""
    with Path(path).open(encoding="utf-8") as handle:
        return [CallRecord(**json.loads(line)) for line in handle if line.strip()]


class RecordingProvider:
    """Wraps any ``LLMProvider`` and appends one ``CallRecord`` per ``complete`` call.

    Failures are recorded too (``error`` set, and ``response`` holding the
    partial reply when the error carries one), then re-raised unchanged.
    """

    def __init__(self, inner: LLMProvider, path: str | PathLike[str]) -> None:
        self._inner = inner
        self._path = Path(path)

    def __repr__(self) -> str:
        return f"RecordingProvider(inner={self._inner!r}, path={str(self._path)!r})"

    @property
    def settings(self) -> LLMSettings:
        return self._inner.settings

    @property
    def path(self) -> Path:
        return self._path

    def complete(self, request: ChatRequest) -> ChatResponse:
        started_at = datetime.now(UTC).isoformat()
        started = time.perf_counter()
        try:
            response = self._inner.complete(request)
        except Exception as exc:
            partial = getattr(exc, "response", None)
            self._append(CallRecord(
                request_id=request.request_id,
                settings=settings_dict(self.settings),
                messages=_messages(request),
                response=response_dict(partial) if isinstance(partial, ChatResponse) else None,
                error={"type": type(exc).__name__, "message": str(exc)},
                started_at=started_at,
                latency_seconds=time.perf_counter() - started,
            ))
            raise
        self._append(CallRecord(
            request_id=request.request_id,
            settings=settings_dict(self.settings),
            messages=_messages(request),
            response=response_dict(response),
            error=None,
            started_at=started_at,
            latency_seconds=time.perf_counter() - started,
        ))
        return response

    def _append(self, record: CallRecord) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(record.to_json() + "\n")


def _messages(request: ChatRequest) -> list[dict]:
    return [{"role": message.role, "content": message.content} for message in request.messages]
