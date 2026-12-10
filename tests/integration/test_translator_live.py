"""One live Translator run on max_integer (06.2). Recorded for calibration, not asserted.

Needs ``LLM_API_KEY`` and Dafny on PATH. Run with ``pytest -s -m llm_live`` to see the record line.
"""

import json
import os
import shutil
from pathlib import Path

import pytest

from dafny_agents.agents.base import AgentStatus
from dafny_agents.agents.candidate import check_contract_vacuity, evaluate_candidate
from dafny_agents.agents.messages import AgentInput
from dafny_agents.agents.translator import TranslatorAgent, check_translation
from dafny_agents.evaluation.contract_adequacy import check_contract_adequacy
from dafny_agents.llm import OpenAICompatibleProvider, load_settings

pytestmark = [
    pytest.mark.llm_live,
    pytest.mark.dafny_integration,
    pytest.mark.skipif(not os.environ.get("LLM_API_KEY"), reason="LLM_API_KEY is not set"),
    pytest.mark.skipif(shutil.which("dafny") is None, reason="Dafny is not on PATH"),
]
BENCHMARK = Path(__file__).resolve().parents[2] / "benchmarks" / "max_integer"


def _read(name):
    return (BENCHMARK / name).read_text(encoding="utf-8")


def test_one_live_translation_of_max_integer():
    agent = TranslatorAgent(OpenAICompatibleProvider(load_settings()))
    task = AgentInput(requirements=_read("requirements.md"), signature=_read("signature.dfy").strip(),
                      candidate_source=None, frozen_contract=None)
    result = agent.propose(task, request_id="translator-live")
    usage = result.call.usage
    record = {
        "agent_status": result.status.value,
        "prompt_version": result.prompt_version,
        "model": result.call.model,
        "input_tokens": usage.input_tokens if usage else None,
        "output_tokens": usage.output_tokens if usage else None,
        "latency_seconds": round(result.call.latency_seconds, 2),
    }
    if result.status is AgentStatus.PROPOSED:
        program = result.response.program
        check = check_translation(program, task.signature)
        record["shape_problems"] = list(check.problems)
        if check.ok:
            evaluation = evaluate_candidate(program, frozen_contract=None)
            record["verification"] = evaluation.verdict.value
            record["vacuity"] = check_contract_vacuity(check.frozen, program).status.value
            report = check_contract_adequacy(_read("verified.dfy"), program, buggy_source=_read("buggy.dfy"))
            record["adequacy"] = report.verdict.value
            record["adequacy_failed"] = [item.value for item in report.failed]
            record["contract_sha256"] = check.frozen.sha256
    print("translator-live", json.dumps(record))
    assert result.status in AgentStatus
