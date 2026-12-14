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
from .candidate import (
    CandidateEvaluation,
    CandidateVerdict,
    VacuityCheck,
    VacuityStatus,
    check_contract_vacuity,
    evaluate_candidate,
)
from .messages import (
    AgentInput,
    AttemptSummary,
    DiagnosticView,
    FuzzFailureView,
    diagnostics_view,
    scrub_paths,
)
from .prompting import render_contract
from .schemas import CorrectorResponse, Diagnosis, ProverResponse, TranslatorResponse

__all__ = [
    "Agent", "AgentInput", "AgentResult", "AgentStatus", "AttemptSummary", "BaseAgent",
    "CallSummary", "CandidateEvaluation", "CandidateVerdict", "CorrectorResponse", "Diagnosis",
    "DiagnosticView", "FuzzFailureView", "ProverResponse", "ResponseParseError", "TranslatorResponse",
    "VacuityCheck", "VacuityStatus", "check_contract_vacuity", "diagnostics_view", "evaluate_candidate",
    "parse_response", "render_contract", "scrub_paths",
]
