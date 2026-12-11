"""Agent interfaces, structured responses and prompting helpers (06.1)."""

from .base import (
    Agent,
    AgentResult,
    AgentStatus,
    BaseAgent,
    CallSummary,
    ResponseParseError,
    parse_response,
)
from .messages import (
    AgentInput,
    AttemptSummary,
    DiagnosticView,
    FuzzFailureView,
    diagnostics_view,
    scrub_paths,
)
from .schemas import CorrectorResponse, Diagnosis, ProverResponse, TranslatorResponse

__all__ = [
    "Agent", "AgentInput", "AgentResult", "AgentStatus", "AttemptSummary", "BaseAgent",
    "CallSummary", "CorrectorResponse", "Diagnosis", "DiagnosticView", "FuzzFailureView",
    "ProverResponse", "ResponseParseError", "TranslatorResponse", "diagnostics_view",
    "parse_response", "scrub_paths",
]
