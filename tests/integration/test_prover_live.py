"""Prover agent (06.3) against the configured live endpoint: one attempt per proof-only benchmark.

The result (verdict, tokens, prompt version) and the call transcript are written under
``build/agent-runs/prover-live/`` for 06.5 calibration. A failed proof is recorded, not failed.
"""

import json
import os
import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest

from dafny_agents.agents.base import AgentStatus
from dafny_agents.agents.candidate import CandidateVerdict, evaluate_candidate
from dafny_agents.agents.messages import AgentInput, diagnostics_view
from dafny_agents.agents.prover import ProverAgent
from dafny_agents.llm import OpenAICompatibleProvider, RecordingProvider, load_settings
from dafny_agents.safeguards.specification import freeze_specification

pytestmark = [
    pytest.mark.llm_live,
    pytest.mark.dafny_integration,
    pytest.mark.skipif(not os.environ.get("LLM_API_KEY"), reason="LLM_API_KEY is not set"),
    pytest.mark.skipif(shutil.which("dafny") is None, reason="Dafny is not on PATH"),
]
ROOT = Path(__file__).resolve().parents[2]
BENCHMARKS = ROOT / "benchmarks"
RECORDS = ROOT / "build" / "agent-runs" / "prover-live"


@pytest.mark.parametrize("benchmark", ["array_max", "linear_search"])
def test_one_live_prover_attempt_is_recorded(benchmark):
    source = (BENCHMARKS / benchmark / "incomplete.dfy").read_text(encoding="utf-8")
    frozen = freeze_specification(source)
    start = evaluate_candidate(source, frozen_contract=frozen, preserve_executable_of=source)
    assert start.verdict is CandidateVerdict.VERIFICATION_FAILED

    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    RECORDS.mkdir(parents=True, exist_ok=True)
    transcript = RECORDS / f"{benchmark}-{stamp}.jsonl"
    provider = RecordingProvider(OpenAICompatibleProvider(load_settings()), transcript)
    agent = ProverAgent(provider)
    task = AgentInput(
        requirements=None, signature=None, candidate_source=source, frozen_contract=frozen,
        diagnostics=diagnostics_view(start.outcome, source),
    )
    result = agent.propose(task, request_id=f"prover-live-{benchmark}")

    verdict = None
    if result.status is AgentStatus.PROPOSED:
        evaluation = evaluate_candidate(
            result.response.program, frozen_contract=frozen, preserve_executable_of=source,
        )
        verdict = evaluation.verdict.value
    usage = result.call.usage
    record = {
        "benchmark": benchmark,
        "attempts": 1,
        "agent_status": result.status.value,
        "verdict": verdict,
        "verified": verdict == CandidateVerdict.VERIFIED.value,
        "input_tokens": usage.input_tokens if usage else None,
        "output_tokens": usage.output_tokens if usage else None,
        "latency_seconds": result.call.latency_seconds,
        "model": result.call.model,
        "prompt_version": result.prompt_version,
        "transcript": transcript.name,
    }
    (RECORDS / f"{benchmark}-{stamp}.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(record))

    assert transcript.exists()
    assert result.status is not AgentStatus.PROVIDER_REJECTED, result.error
    assert verdict not in (CandidateVerdict.TOOL_ERROR.value, CandidateVerdict.UNKNOWN.value)
