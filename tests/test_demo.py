"""Exercise real Dafny, Python compilation and the repair loop without a paid model."""

import shutil
from pathlib import Path

import pytest

from dafny_agents.pipeline import Problem, run

pytestmark = [
    pytest.mark.dafny_integration,
    pytest.mark.skipif(not shutil.which("dafny"), reason="Dafny is not on PATH"),
]


@pytest.mark.parametrize("name,variant,expected", [
    ("max_integer", "buggy", "counterexample"),
    ("array_max", "buggy", "counterexample"),
    ("linear_search", "buggy", "counterexample"),
    ("array_max", "incomplete", "unproved"),
    ("linear_search", "incomplete", "unproved"),
])
def test_repair(name, variant, expected):
    problem = Problem.load(name, variant)
    reference = Path("benchmarks", name, "verified.dfy").read_text()
    replies = iter([problem.initial, reference])
    attempts = run(problem, lambda _: next(replies), 2, execute=True, count=1, seed=42)
    assert attempts[0].status == expected, attempts
    assert attempts[1].role == ("prover" if expected == "unproved" else "corrector")
    assert attempts[1].status == "verified+tested", attempts
    assert attempts[1].tests > 1


def test_translation_without_execution():
    problem = Problem.load("max_integer")
    attempt = run(problem, lambda _: "{ larger := if first > second then first else second; }",
                  1, execute=False, count=0, seed=42)[0]
    assert attempt.status == "verified", attempt
    assert attempt.tests == 0
