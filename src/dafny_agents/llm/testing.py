"""A scripted provider for tests: no network, no key."""

from collections.abc import Iterable

from .config import LLMSettings
from .types import ChatRequest, ChatResponse


class FakeProvider:
    """Answers each ``complete`` with the next scripted item.

    A ``str`` becomes a ``ChatResponse`` with ``finish_reason="stop"``; a
    ``ChatResponse`` is returned as is; an ``Exception`` is raised. Every
    request is kept in ``requests``. Running out of script raises
    ``AssertionError`` so an unplanned call fails loudly.
    """

    def __init__(self, responses: Iterable[str | ChatResponse | Exception],
                 settings: LLMSettings | None = None) -> None:
        self._script = list(responses)
        self._settings = settings or LLMSettings(model="fake-model")
        self.requests: list[ChatRequest] = []

    @property
    def settings(self) -> LLMSettings:
        return self._settings

    @property
    def remaining(self) -> int:
        return len(self._script)

    def complete(self, request: ChatRequest) -> ChatResponse:
        self.requests.append(request)
        if not self._script:
            raise AssertionError(
                f"FakeProvider script exhausted after {len(self.requests) - 1} call(s)")
        item = self._script.pop(0)
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, ChatResponse):
            return item
        return ChatResponse(
            content=item, reasoning_content=None, finish_reason="stop", usage=None,
            model=self._settings.model, response_id=None, latency_seconds=0.0)
