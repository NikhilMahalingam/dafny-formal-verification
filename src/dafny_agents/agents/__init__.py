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
from .corrector import CorrectorAgent
from .messages import (
    AgentInput,
    AttemptSummary,
    DiagnosticView,
    FuzzFailureView,
    diagnostics_view,
    scrub_paths,
)
from .prompting import render_contract
from .prover import ProverAgent, suggest_from_diagnostics
from .schemas import CorrectorResponse, Diagnosis, ProverResponse, TranslatorResponse

from .translator import TranslationCheck, TranslatorAgent, check_translation, check_translation_shape

__all__ = [
    "Agent", "AgentInput", "AgentResult", "AgentStatus", "AttemptSummary", "BaseAgent",
    "CallSummary", "CandidateEvaluation", "CandidateVerdict", "CorrectorAgent", "CorrectorResponse", "Diagnosis",
    "DiagnosticView", "FuzzFailureView", "ProverAgent", "ProverResponse", "ResponseParseError", "TranslationCheck", "TranslatorAgent", "TranslatorResponse",
    "VacuityCheck", "VacuityStatus", "check_contract_vacuity", "check_translation", "check_translation_shape", "diagnostics_view", "evaluate_candidate",
    "parse_response", "render_contract", "scrub_paths", "suggest_from_diagnostics",
]
