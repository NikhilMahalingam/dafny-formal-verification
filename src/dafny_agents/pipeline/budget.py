"""Run budget (06.5): model calls, per-agent attempts, tokens and soft wall time."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

from ..llm.types import ChatRequest, TokenUsage

ESTIMATE_PROMPT_BYTES_PER_TOKEN = 3


@dataclass(frozen=True)
class Budget:
    max_model_calls: int = 8
    prover_attempts: int = 3
    corrector_attempts: int = 4
    translator_attempts: int = 2  # shape/resolution retries for translate mode
    max_total_tokens: int = 200_000
    max_wall_seconds: float = 900  # soft: checked between steps
    provider_retry_backoff: float = 5  # after PROVIDER_UNAVAILABLE, once per call

    def __post_init__(self) -> None:
        for name in ("max_model_calls", "prover_attempts", "corrector_attempts",
                     "translator_attempts", "max_total_tokens"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a non-negative integer")
        if not self.max_wall_seconds > 0:
            raise ValueError("max_wall_seconds must be positive")
        if not self.provider_retry_backoff >= 0:
            raise ValueError("provider_retry_backoff must be non-negative")


class Limit(StrEnum):
    """The budget limit that stopped a run."""

    MODEL_CALLS = "max_model_calls"
    TOKENS = "max_total_tokens"
    WALL_TIME = "max_wall_seconds"
    PROVER_ATTEMPTS = "prover_attempts"
    CORRECTOR_ATTEMPTS = "corrector_attempts"
    TRANSLATOR_ATTEMPTS = "translator_attempts"


def request_bytes(request: ChatRequest) -> int:
    """UTF-8 size of every message in ``request``."""
    return sum(len(message.content.encode("utf-8", errors="surrogatepass")) for message in request.messages)


def estimate_usage(request: ChatRequest, max_output_tokens: int) -> TokenUsage:
    """Conservative count for a call whose server reported no usage:
    ``max_output_tokens`` output plus the prompt's UTF-8 bytes divided by 3 as input."""
    return TokenUsage(
        input_tokens=-(-request_bytes(request) // ESTIMATE_PROMPT_BYTES_PER_TOKEN),
        output_tokens=max_output_tokens,
    )


class BudgetTracker:
    """Counts what a run has spent. One instance per run; not thread-safe."""

    def __init__(self, budget: Budget, clock: Callable[[], float]) -> None:
        self.budget = budget
        self._clock = clock
        self._started = clock()
        self.model_calls = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.estimated_calls = 0
        self.attempts: dict[str, int] = {"translator": 0, "prover": 0, "corrector": 0}

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    @property
    def usage(self) -> TokenUsage:
        return TokenUsage(self.input_tokens, self.output_tokens)

    def elapsed(self) -> float:
        return self._clock() - self._started

    def attempts_left(self, agent: str) -> int:
        limit = {
            "translator": self.budget.translator_attempts,
            "prover": self.budget.prover_attempts,
            "corrector": self.budget.corrector_attempts,
        }[agent]
        return limit - self.attempts[agent]

    def wall_exceeded(self) -> bool:
        return self.elapsed() >= self.budget.max_wall_seconds

    def call_blocker(self) -> Limit | None:
        """The limit that forbids one more outbound request, or None."""
        if self.model_calls >= self.budget.max_model_calls:
            return Limit.MODEL_CALLS
        if self.total_tokens >= self.budget.max_total_tokens:
            return Limit.TOKENS
        if self.wall_exceeded():
            return Limit.WALL_TIME
        return None

    def record_call(self, usage: TokenUsage | None, request: ChatRequest | None,
                    max_output_tokens: int) -> tuple[TokenUsage, bool]:
        """Count one outbound request; returns the usage counted and whether it was estimated."""
        self.model_calls += 1
        estimated = usage is None
        if usage is None:
            usage = (estimate_usage(request, max_output_tokens) if request is not None
                     else TokenUsage(0, max_output_tokens))
            self.estimated_calls += 1
        self.input_tokens += usage.input_tokens
        self.output_tokens += usage.output_tokens
        return usage, estimated
