"""One live Corrector (06.4) attempt per failing benchmark variant, checked with Dafny 4.11.

Needs ``LLM_API_KEY`` in the environment and Dafny on PATH; skipped otherwise. The model gets
the requirements, the frozen contract, real Dafny diagnostics and one concrete failing case.
"""

import os
import shutil
from pathlib import Path

import pytest

from dafny_agents.agents.base import AgentStatus
from dafny_agents.agents.candidate import CandidateVerdict, evaluate_candidate
from dafny_agents.agents.corrector import CorrectorAgent
from dafny_agents.agents.messages import AgentInput, FuzzFailureView, diagnostics_view
from dafny_agents.agents.schemas import Diagnosis
from dafny_agents.llm import OpenAICompatibleProvider, load_settings
from dafny_agents.oracles import ORACLE_RULES
from dafny_agents.safeguards.specification import freeze_specification

pytestmark = [
    pytest.mark.llm_live,
    pytest.mark.dafny_integration,
    pytest.mark.skipif(not os.environ.get("LLM_API_KEY"), reason="LLM_API_KEY is not set"),
    pytest.mark.skipif(shutil.which("dafny") is None, reason="Dafny is not on PATH"),
]
BENCHMARKS = Path(__file__).resolve().parents[2] / "benchmarks"
# A concrete failing case per benchmark, as the fuzzer reports it: (arguments, observed result).
COUNTEREXAMPLES = {
    "max_integer": ((1, 2), 1),
    "array_max": (([1, 5],), 1),
    "linear_search": (([1, 2], 2), -1),
}


@pytest.mark.parametrize("benchmark", sorted(COUNTEREXAMPLES))
def test_one_live_repair_attempt(benchmark):
    folder = BENCHMARKS / benchmark
    source = (folder / "buggy.dfy").read_text(encoding="utf-8")
    frozen = freeze_specification(source)
    current = evaluate_candidate(source, frozen_contract=frozen)
    arguments, observed = COUNTEREXAMPLES[benchmark]
    task = AgentInput(
        requirements=(folder / "requirements.md").read_text(encoding="utf-8"),
        signature=None,
        candidate_source=source,
        frozen_contract=frozen,
        diagnostics=diagnostics_view(current.outcome, source) if current.outcome else (),
        fuzz_failures=(FuzzFailureView(arguments, observed, "wrong_result", ORACLE_RULES[benchmark]),),
    )

    result = CorrectorAgent(OpenAICompatibleProvider(load_settings())).propose(
        task, request_id=f"corrector-live-{benchmark}")

    assert result.status is AgentStatus.PROPOSED, result.error
    assert result.response.diagnosis in set(Diagnosis)
    print(f"{benchmark}: diagnosis={result.response.diagnosis.value}")
    # Live runs are recorded for 06.5 calibration, not asserted (06.4 plan): print, don't require VERIFIED.
    if result.response.program is None:
        print(f"{benchmark}: contract_suspect without a program")
        return
    evaluation = evaluate_candidate(result.response.program, frozen_contract=frozen)
    print(f"{benchmark}: verdict={evaluation.verdict.value}")
    assert isinstance(evaluation.verdict, CandidateVerdict)
