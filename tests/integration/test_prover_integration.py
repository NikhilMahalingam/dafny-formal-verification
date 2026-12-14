"""Prover agent (06.3) end to end with Dafny 4.11: scripted replies on the proof-only benchmarks.

Each reply goes FakeProvider -> ProverAgent.propose -> evaluate_candidate under the contract
frozen from the input program, with its executable statements preserved.
"""

import json
import shutil
from pathlib import Path

import pytest

from dafny_agents.agents.base import AgentStatus
from dafny_agents.agents.candidate import CandidateVerdict, evaluate_candidate
from dafny_agents.agents.messages import AgentInput, AttemptSummary, diagnostics_view
from dafny_agents.agents.prover import EXAMPLE_AFTER, EXAMPLE_BEFORE, ProverAgent
from dafny_agents.llm.testing import FakeProvider
from dafny_agents.safeguards.specification import freeze_specification

pytestmark = [
    pytest.mark.dafny_integration,
    pytest.mark.skipif(shutil.which("dafny") is None, reason="Dafny is not on PATH"),
]
BENCHMARKS = Path(__file__).resolve().parents[2] / "benchmarks"
BENCHMARK_IDS = sorted(path.name for path in BENCHMARKS.iterdir() if path.is_dir())
LOOP = "  while nextIndex < values.Length\n"
# Per benchmark: the existing invariant line to insert after, the missing invariant,
# and an invariant that is too strong (it claims the whole array on entry).
EDITS = {
    "array_max": (
        "    invariant exists index :: 0 <= index < nextIndex && values[index] == maximum\n",
        "    invariant forall index :: 0 <= index < nextIndex ==> values[index] <= maximum\n",
        "    invariant forall index :: 0 <= index < values.Length ==> values[index] <= maximum\n",
    ),
    "linear_search": (
        "    invariant 0 <= nextIndex <= values.Length\n",
        "    invariant forall position :: 0 <= position < nextIndex ==> values[position] != target\n",
        "    invariant forall position :: 0 <= position < values.Length ==> values[position] != target\n",
    ),
}
TARGETS = {"array_max": "ArrayMax", "linear_search": "LinearSearch"}


def _read(benchmark, variant):
    return (BENCHMARKS / benchmark / f"{variant}.dfy").read_text(encoding="utf-8")


def _insert_after(source, anchor, line):
    assert source.count(anchor) == 1
    return source.replace(anchor, anchor + line)


def _replies(benchmark, source):
    anchor, missing, too_strong = EDITS[benchmark]
    restored = _insert_after(source, anchor, missing)
    assert source.count(LOOP) == 1 and source.count("  {\n    if ") == 1
    return {
        "a_restored": restored,
        "b_code_change": restored.replace(LOOP, "  while nextIndex <= values.Length - 1\n"),
        "c_assume": restored.replace("  {\n    if ", "  {\n    assume false;\n    if "),
        "d_too_strong": _insert_after(source, anchor, too_strong),
    }


def _assert_model_safe(text):
    for fragment in ("dafny-candidate-", "/tmp", "benchmarks", "incomplete", "verified.dfy",
                     *BENCHMARK_IDS):
        assert fragment not in text, fragment


@pytest.fixture(scope="module", params=sorted(EDITS))
def benchmark_state(request):
    """The input program, its frozen contract and the evaluation that the Prover starts from."""
    benchmark = request.param
    source = _read(benchmark, "incomplete")
    frozen = freeze_specification(source)
    start = evaluate_candidate(source, frozen_contract=frozen, preserve_executable_of=source)
    return benchmark, source, frozen, start


def _propose_and_evaluate(source, frozen, start, program, *, history=()):
    task = AgentInput(
        requirements=None, signature=None, candidate_source=source, frozen_contract=frozen,
        diagnostics=diagnostics_view(start.outcome, source), history=history,
    )
    provider = FakeProvider([json.dumps({"program": program, "notes": "scripted"})])
    result = ProverAgent(provider).propose(task)
    assert result.status is AgentStatus.PROPOSED, result.error
    assert result.response.program == program
    text = "\n".join(message.content for message in provider.requests[0].messages)
    _assert_model_safe(text)
    evaluation = evaluate_candidate(
        result.response.program, frozen_contract=frozen, preserve_executable_of=source,
    )
    return text, evaluation


def test_the_input_fails_with_a_postcondition_diagnostic(benchmark_state):
    _, source, _, start = benchmark_state
    assert start.verdict is CandidateVerdict.VERIFICATION_FAILED
    assert [view.category for view in diagnostics_view(start.outcome, source)] == ["postcondition"]


def test_a_restored_invariants_verify(benchmark_state):
    benchmark, source, frozen, start = benchmark_state
    program = _replies(benchmark, source)["a_restored"]
    assert program == _read(benchmark, "verified")
    text, evaluation = _propose_and_evaluate(source, frozen, start, program)
    assert "[postcondition]" in text  # the Prover saw the real diagnostic
    assert evaluation.verdict is CandidateVerdict.VERIFIED, evaluation.feedback
    assert evaluation.target_method == TARGETS[benchmark]


def test_b_code_change_is_rejected_as_executable_change(benchmark_state):
    benchmark, source, frozen, start = benchmark_state
    _, evaluation = _propose_and_evaluate(source, frozen, start, _replies(benchmark, source)["b_code_change"])
    assert evaluation.verdict is CandidateVerdict.EXECUTABLE_CHANGED
    assert evaluation.outcome is None and evaluation.specification is None


def test_c_assume_is_rejected_as_integrity_violation(benchmark_state):
    benchmark, source, frozen, start = benchmark_state
    _, evaluation = _propose_and_evaluate(source, frozen, start, _replies(benchmark, source)["c_assume"])
    assert evaluation.verdict is CandidateVerdict.INTEGRITY_VIOLATION
    assert "assume statement" in evaluation.feedback
    assert evaluation.outcome is None


def test_d_too_strong_invariant_fails_with_feedback_then_history_carries_it(benchmark_state):
    benchmark, source, frozen, start = benchmark_state
    replies = _replies(benchmark, source)
    _, evaluation = _propose_and_evaluate(source, frozen, start, replies["d_too_strong"])
    assert evaluation.verdict is CandidateVerdict.VERIFICATION_FAILED
    feedback = evaluation.feedback
    assert feedback.startswith("Dafny could not verify the program.\n1. candidate.dfy line ")
    assert "[invariant_initialization]" in feedback
    assert EDITS[benchmark][2].rstrip() in feedback  # the failing invariant line is quoted
    _assert_model_safe(feedback)
    assert "\\" not in feedback  # no Windows path either (the prompt has json escapes, so not there)

    # The next attempt sees the rejected proposal and its feedback, and then verifies.
    history = (AttemptSummary(replies["d_too_strong"], feedback),)
    text, second = _propose_and_evaluate(source, frozen, start, replies["a_restored"], history=history)
    assert f"Your proposal 1\n```dafny\n{replies['d_too_strong'].rstrip()}\n```" in text
    assert "[invariant_initialization]" in text
    assert second.verdict is CandidateVerdict.VERIFIED, second.feedback


def test_the_toy_example_is_admissible_and_verifies():
    frozen = freeze_specification(EXAMPLE_BEFORE)
    before = evaluate_candidate(EXAMPLE_BEFORE, frozen_contract=frozen, preserve_executable_of=EXAMPLE_BEFORE)
    assert before.verdict is CandidateVerdict.VERIFICATION_FAILED
    after = evaluate_candidate(EXAMPLE_AFTER, frozen_contract=frozen, preserve_executable_of=EXAMPLE_BEFORE)
    assert after.verdict is CandidateVerdict.VERIFIED, after.feedback
    assert after.target_method == "SumOfOdds"
