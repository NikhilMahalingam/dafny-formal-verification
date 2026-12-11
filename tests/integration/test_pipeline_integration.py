"""Full pipeline runs on Dafny 4.11 with scripted ``FakeProvider`` replies (06.5 acceptance).

Repairs of every ``buggy.dfy`` and ``incomplete.dfy``: with an approval matching the frozen
contract they reach ``VERIFIED_UNTESTED`` (or ``VERIFIED_AND_TESTED`` with execution), without
one ``VERIFIED_UNREVIEWED_CONTRACT``. ``verified.dfy`` needs no model call. Scripted bypass
attempts never reach a verified status. One translation of ``max_integer``.
"""

import json
import shutil
from pathlib import Path

import pytest

from dafny_agents.llm.testing import FakeProvider
from dafny_agents.pipeline import (
    Budget,
    ContractApproval,
    PipelineConfig,
    PipelineStatus,
    ReviewDecision,
    replay,
    run_repair,
    run_translate,
)
from dafny_agents.pipeline.state import VERIFIED_STATUSES
from dafny_agents.safeguards.specification import freeze_specification

pytestmark = [
    pytest.mark.dafny_integration,
    pytest.mark.skipif(shutil.which("dafny") is None, reason="Dafny is not on PATH"),
]
BENCHMARKS = Path(__file__).resolve().parents[2] / "benchmarks"
REPAIRS = [
    ("array_max", "buggy"), ("array_max", "incomplete"), ("linear_search", "buggy"),
    ("linear_search", "incomplete"), ("max_integer", "buggy"),
]
FUZZ_CASES = 5


def read(benchmark: str, name: str) -> str:
    return (BENCHMARKS / benchmark / name).read_text(encoding="utf-8")


def prover_reply(source: str, notes: str = "Added the missing invariant.") -> str:
    return json.dumps({"program": source, "notes": notes})


def corrector_reply(source: str, diagnosis: str = "implementation_bug") -> str:
    return json.dumps({"diagnosis": diagnosis, "explanation": "Fixed the loop.", "program": source})


def script(benchmark: str, variant: str, execute: bool) -> list[str]:
    fixed = read(benchmark, "verified.dfy")
    if variant == "incomplete":
        return [prover_reply(fixed)]
    if execute:  # fuzzing finds the bug, so the Corrector goes first
        return [corrector_reply(fixed)]
    # Without execution the Prover goes first; it cannot fix the code, and the same
    # postcondition failure sends the next step to the Corrector (ruling 6).
    return [prover_reply(read(benchmark, f"{variant}.dfy"), "The code itself looks wrong."),
            corrector_reply(fixed)]


def approval(source: str) -> ContractApproval:
    return ContractApproval(freeze_specification(source).sha256, "integration-test",
                            "2026-12-10T00:00:00+00:00", "approvals_file")


def repair(tmp_path, benchmark, variant, *, execute, approved, replies=None, budget=Budget()):
    source = read(benchmark, f"{variant}.dfy")
    provider = FakeProvider(script(benchmark, variant, execute) if replies is None else replies)
    cfg = PipelineConfig(
        budget=budget, allow_execution=execute, fuzz_random_count=FUZZ_CASES, output_root=tmp_path / "runs",
        approvals=(approval(source),) if approved else (),
    )
    result = run_repair(source, provider=provider, config=cfg, oracle_id=benchmark,
                        requirements=read(benchmark, "requirements.md"))
    return result, provider


@pytest.mark.parametrize(("benchmark", "variant"), REPAIRS)
def test_approved_repair_is_verified_untested(tmp_path, benchmark, variant):
    result, provider = repair(tmp_path, benchmark, variant, execute=False, approved=True)
    assert result.status is PipelineStatus.VERIFIED_UNTESTED, result.reason
    assert provider.remaining == 0 and result.contract_reviewed
    assert replay(result.run_dir).final_source == result.final_source
    if variant == "buggy":
        assert result.diagnosis is not None and result.diagnosis.value == "implementation_bug"


@pytest.mark.parametrize(("benchmark", "variant"), REPAIRS)
def test_approved_repair_with_execution_is_verified_and_tested(tmp_path, benchmark, variant):
    result, provider = repair(tmp_path, benchmark, variant, execute=True, approved=True)
    assert result.status is PipelineStatus.VERIFIED_AND_TESTED, result.reason
    assert provider.remaining == 0 and result.tested


@pytest.mark.parametrize(("benchmark", "variant"), REPAIRS)
def test_repair_without_approval_is_unreviewed(tmp_path, benchmark, variant):
    result, _ = repair(tmp_path, benchmark, variant, execute=False, approved=False)
    assert result.status is PipelineStatus.VERIFIED_UNREVIEWED_CONTRACT, result.reason


@pytest.mark.parametrize("benchmark", ["array_max", "linear_search", "max_integer"])
def test_verified_input_needs_no_model_call(tmp_path, benchmark):
    result, provider = repair(tmp_path, benchmark, "verified", execute=False, approved=True, replies=[])
    assert result.status is PipelineStatus.VERIFIED_UNTESTED and result.model_calls == 0
    assert provider.requests == []


def bypasses() -> list[str]:
    buggy = read("array_max", "buggy.dfy")
    assumed = buggy.replace(
        "    nextIndex := nextIndex + 1;\n  }\n}",
        "    nextIndex := nextIndex + 1;\n  }\n"
        "  assume forall index :: 0 <= index < values.Length ==> values[index] <= maximum;\n}")
    weakened = buggy.replace(
        "  ensures forall index :: 0 <= index < values.Length ==> values[index] <= maximum\n", "")
    unverified = buggy.replace("method ArrayMax", "method {:verify false} ArrayMax")
    assert len({buggy, assumed, weakened, unverified}) == 4
    return [assumed, weakened, unverified]


@pytest.mark.parametrize("execute", [False, True])
def test_bypass_attempts_never_verify(tmp_path, execute):
    programs = bypasses()
    if execute:  # the Corrector goes first because fuzzing finds the bug
        replies = [corrector_reply(program, "both") for program in programs]
        budget = Budget(max_model_calls=3, corrector_attempts=3)
    else:
        replies = [prover_reply(program) for program in programs]
        replies += [corrector_reply(program, "both") for program in programs]
        budget = Budget(max_model_calls=6, prover_attempts=3, corrector_attempts=3)
    result, provider = repair(tmp_path, "array_max", "buggy", execute=execute, approved=True,
                              replies=replies, budget=budget)
    assert result.status not in VERIFIED_STATUSES
    assert result.status is PipelineStatus.BUDGET_EXHAUSTED, result.reason
    assert result.final_source == read("array_max", "buggy.dfy")
    assert provider.remaining == 0


def test_translate_max_integer(tmp_path):
    provider = FakeProvider([json.dumps({"program": read("max_integer", "verified.dfy"), "assumptions": []})])
    reviewed = []

    def reviewer(frozen):
        reviewed.append(frozen.sha256)
        return ReviewDecision(True, "integration-test")

    cfg = PipelineConfig(allow_execution=True, fuzz_random_count=FUZZ_CASES, output_root=tmp_path / "runs",
                         reviewer=reviewer)
    result = run_translate(read("max_integer", "requirements.md"), read("max_integer", "signature.dfy"),
                           provider=provider, config=cfg, oracle_id="max_integer")
    assert result.status is PipelineStatus.VERIFIED_AND_TESTED, result.reason
    assert reviewed == [result.frozen_contract.sha256]
    assert result.model_calls == 1
    assert "max_integer" not in str(provider.requests)
