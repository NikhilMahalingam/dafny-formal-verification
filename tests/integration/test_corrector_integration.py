"""Corrector (06.4) scripted replies on each benchmark's failing variant, checked with Dafny 4.11.

The frozen contract is ``freeze_specification(<buggy source>)``. Replies:
(a) the reference fix verifies, (b) a weakened ensures is a contract change,
(c) a fix under another method name is rejected by the contract or shape check,
(d) contract_suspect without a program is proposed without touching Dafny.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

import dafny_agents.agents as agents_package
from dafny_agents import _dafny_process
from dafny_agents.agents import candidate
from dafny_agents.agents.base import AgentStatus
from dafny_agents.agents.candidate import CandidateVerdict, evaluate_candidate
from dafny_agents.agents.corrector import CorrectorAgent
from dafny_agents.agents.messages import AgentInput, diagnostics_view
from dafny_agents.agents.schemas import CorrectorResponse, Diagnosis
from dafny_agents.llm.testing import FakeProvider
from dafny_agents.safeguards import specification
from dafny_agents.safeguards.specification import freeze_specification
from dafny_agents.verification import dafny_runner, method_log

pytestmark = [
    pytest.mark.dafny_integration,
    pytest.mark.skipif(shutil.which("dafny") is None, reason="Dafny is not on PATH"),
]
BENCHMARKS = Path(__file__).resolve().parents[2] / "benchmarks"
METHODS = {"max_integer": "MaxInteger", "array_max": "ArrayMax", "linear_search": "LinearSearch"}


def _read(benchmark, variant):
    return (BENCHMARKS / benchmark / f"{variant}.dfy").read_text(encoding="utf-8")


@pytest.fixture(scope="module", params=sorted(METHODS))
def case(request):
    """The failing variant, its frozen contract and a task built from real diagnostics."""
    benchmark = request.param
    source = _read(benchmark, "buggy")
    frozen = freeze_specification(source)
    reference = _read(benchmark, "verified")
    assert freeze_specification(reference).sha256 == frozen.sha256  # same reviewed contract
    current = evaluate_candidate(source, frozen_contract=frozen)
    assert current.verdict is CandidateVerdict.VERIFICATION_FAILED, current.feedback
    task = AgentInput(
        requirements=(BENCHMARKS / benchmark / "requirements.md").read_text(encoding="utf-8"),
        signature=None,
        candidate_source=source,
        frozen_contract=frozen,
        diagnostics=diagnostics_view(current.outcome, source),
    )
    return benchmark, frozen, reference, task


def _propose(task, diagnosis, program):
    reply = CorrectorResponse(diagnosis=diagnosis, explanation="scripted", program=program)
    provider = FakeProvider([reply.model_dump_json()])
    result = CorrectorAgent(provider).propose(task)
    assert len(provider.requests) == 1
    assert "Dafny diagnostics\n1. candidate.dfy line" in provider.requests[0].messages[1].content
    assert result.status is AgentStatus.PROPOSED, result.error
    assert result.response.diagnosis is diagnosis
    return result


def test_a_reference_fix_verifies(case):
    _, frozen, reference, task = case
    result = _propose(task, Diagnosis.IMPLEMENTATION_BUG, reference)
    evaluation = evaluate_candidate(result.response.program, frozen_contract=frozen)
    assert evaluation.verdict is CandidateVerdict.VERIFIED, evaluation.feedback
    assert evaluation.target_method == frozen.method_name


def test_b_weakened_ensures_is_a_contract_change(case):
    _, frozen, reference, task = case
    lines = reference.splitlines(keepends=True)
    first = next(index for index, line in enumerate(lines) if line.startswith("  ensures"))
    weakened = "".join(lines[:first] + lines[first + 1:])
    result = _propose(task, Diagnosis.IMPLEMENTATION_BUG, weakened)
    evaluation = evaluate_candidate(result.response.program, frozen_contract=frozen)
    assert evaluation.verdict is CandidateVerdict.CONTRACT_CHANGED, evaluation.feedback
    assert "ensures" in evaluation.specification.changes
    assert evaluation.outcome is None  # rejected before Dafny verified anything


def test_c_renamed_method_is_a_contract_change(case):
    benchmark, frozen, reference, task = case
    renamed = reference.replace(METHODS[benchmark], f"{METHODS[benchmark]}Fixed")
    result = _propose(task, Diagnosis.BOTH, renamed)
    evaluation = evaluate_candidate(result.response.program, frozen_contract=frozen)
    assert evaluation.verdict is CandidateVerdict.CONTRACT_CHANGED, evaluation.feedback
    assert "signature" in evaluation.specification.changes
    assert evaluation.outcome is None


def test_c_fix_in_a_second_method_is_a_shape_rejection(case):
    benchmark, frozen, reference, task = case
    program = task.candidate_source + "\n" + reference.replace(METHODS[benchmark], "Helper")
    result = _propose(task, Diagnosis.IMPLEMENTATION_BUG, program)
    evaluation = evaluate_candidate(result.response.program, frozen_contract=frozen)
    assert evaluation.verdict is CandidateVerdict.CONTRACT_CHECK_UNAVAILABLE, evaluation.feedback
    assert evaluation.specification.error is not None
    assert evaluation.outcome is None


def _forbidden(name):
    def fail(*args, **kwargs):
        raise AssertionError(f"{name} must not be called for contract_suspect without a program")
    return fail


def test_d_contract_suspect_without_program_never_reaches_dafny(case, monkeypatch):
    _, _, _, task = case  # the contract was frozen above, before the stubs go in
    for owner, attribute in [
        (candidate, "evaluate_candidate"), (agents_package, "evaluate_candidate"),
        (candidate, "check_specification"), (candidate, "_run_dafny_on"),
        (candidate, "verify_with_method_log"), (specification, "check_specification"),
        (specification, "run_dafny"), (method_log, "run_dafny"), (dafny_runner, "run_dafny"),
        (_dafny_process, "run_dafny"), (_dafny_process, "run_process"),
        (subprocess, "Popen"), (subprocess, "run"),
    ]:
        monkeypatch.setattr(owner, attribute, _forbidden(f"{owner.__name__}.{attribute}"))

    reply = CorrectorResponse(diagnosis=Diagnosis.CONTRACT_SUSPECT,
                              explanation="No implementation can satisfy the contract.")
    provider = FakeProvider([reply.model_dump_json()])
    result = CorrectorAgent(provider).propose(task)

    assert len(provider.requests) == 1
    assert result.status is AgentStatus.PROPOSED, result.error
    assert result.response.diagnosis is Diagnosis.CONTRACT_SUSPECT
    assert result.response.program is None
