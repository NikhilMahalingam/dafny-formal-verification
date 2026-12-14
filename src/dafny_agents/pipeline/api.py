"""Public entry points (06.5): ``run_translate`` and ``run_repair``.

``oracle_id`` selects a fuzzing oracle and its rule text; it is the only benchmark-specific
value accepted and never reaches a prompt. The provider is wrapped in ``RecordingProvider``
here, writing ``calls.jsonl`` into the run directory, so callers must not wrap it again.
"""

from ..llm.types import LLMProvider
from .state import PipelineConfig, PipelineResult, PipelineRun, PipelineTools


def run_translate(requirements: str, signature: str, *, provider: LLMProvider, config: PipelineConfig,
                  oracle_id: str | None = None, tools: PipelineTools | None = None,
                  run_id: str | None = None) -> PipelineResult:
    """Requirements plus a required signature to a verified program (Translator, then the repair loop)."""
    if not (isinstance(requirements, str) and requirements.strip()):
        raise ValueError("requirements must be non-empty text")
    if not (isinstance(signature, str) and signature.strip()):
        raise ValueError("signature must be non-empty text")
    run = PipelineRun("translate", provider, config, tools or PipelineTools(), run_id=run_id,
                      oracle_id=oracle_id, requirements=requirements, signature=signature, source=None)
    return run.execute()


def run_repair(source: str, *, provider: LLMProvider, config: PipelineConfig,
               requirements: str | None = None, oracle_id: str | None = None,
               tools: PipelineTools | None = None, run_id: str | None = None) -> PipelineResult:
    """An existing program to a verified program under its own frozen contract."""
    if not (isinstance(source, str) and source.strip()):
        raise ValueError("source must be non-empty text")
    run = PipelineRun("repair", provider, config, tools or PipelineTools(), run_id=run_id,
                      oracle_id=oracle_id, requirements=requirements, signature=None, source=source)
    return run.execute()
