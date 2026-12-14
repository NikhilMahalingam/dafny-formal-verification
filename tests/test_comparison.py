import json
import sys

import pytest

import evaluate
from dafny_agents import pipeline
from dafny_agents.llm import ModelError
from dafny_agents.pipeline import Attempt, Problem, assemble, prompt, propose


@pytest.fixture
def problem():
    return Problem.load("array_max")


@pytest.mark.parametrize("reply", [
    "method ArrayMax(values: array<int>) returns (maximum: int) {}",
    "{} method Extra() {}",
    "{ } ensures true { }",
    "{ {:verify false} }",
    "{ } /* unfinished",
    "not Dafny",
])
def test_contract_cannot_be_replaced(problem, reply):
    with pytest.raises(ValueError):
        assemble(problem.contract, reply)


def test_markdown_and_comments(problem):
    reply = "```dafny\n{ /* } */ maximum := values[0]; }\n```"
    assert assemble(problem.contract, reply) == problem.contract + "\n{ /* } */ maximum := values[0]; }\n"


def test_prover_cannot_change_program(problem):
    first = Attempt("translator", problem.contract + "\n{ maximum := values[0]; }", "unproved")
    attempt = propose(problem, lambda _: "{ maximum := 1; }", first)
    assert attempt.status == "rejected"
    assert attempt.source == first.source


def test_no_reference_in_prompt(problem):
    text = prompt(problem, "translator")
    assert problem.contract in text and problem.requirements in text
    assert "nextIndex" not in text and "verified.dfy" not in text
    assert "buggy" not in prompt(Problem.load("array_max", "buggy"), "repair")


def test_shared_first_and_independent_retries(problem, monkeypatch):
    prompts = []

    def ask(text):
        prompts.append(text)
        return "{ maximum := values[0]; }"

    def assess(problem, source, role, **settings):
        return Attempt(role, source, "verified" if role == "corrector" else "counterexample", "input [0,1]")

    monkeypatch.setattr(pipeline, "check", assess)
    row = evaluate.compare(problem, ask, 3)
    assert len(prompts) == row["calls"] == 4
    assert prompts[0] == prompts[1] == prompts[2]
    assert "input [0,1]" in prompts[3] and "input [0,1]" not in prompts[0]
    assert not row["first"] and not row["independent"] and row["guided"]
    assert row["attempts"]["independent"][0] == row["attempts"]["guided"][0]


def test_first_pass_needs_one_call(problem, monkeypatch):
    monkeypatch.setattr(pipeline, "check", lambda *args: Attempt("translator", "{}", "verified"))
    row = evaluate.compare(problem, lambda _: "{}", 3)
    assert row["first"] and row["guided"] and row["independent"] and row["calls"] == 1


def test_errors_are_not_model_losses(problem):
    def unavailable(_):
        raise ModelError("HTTP 429")

    error = evaluate.compare(problem, unavailable, 3)
    assert error["calls"] == 1 and not error["complete"]
    assert evaluate.summary([error])["delta"] is None
    loss = dict(first=False, independent=True, guided=False, complete=True)
    assert evaluate.summary([error, loss]) == dict(first=0, independent=1, guided=0, pairs=1,
                                                   errors=1, losses=1, wins=0, delta=-1)


def test_cli_separates_models_and_preserves_reports(tmp_path, monkeypatch):
    path = tmp_path / "run.jsonl"
    monkeypatch.setattr(sys, "argv", ["evaluate.py", "--models", "a", "b", "--benchmark", "max_integer",
                                      "--output", str(path), "--attempts", "2", "--repeats", "2"])
    monkeypatch.setattr(evaluate, "check_environment", lambda _: None)
    monkeypatch.setattr(evaluate, "load_profiles", lambda *args: {k: {"model": k} for k in "ab"})
    monkeypatch.setattr(evaluate, "generate", lambda p, _: "{}" if p["model"] == "a" else "invalid")
    monkeypatch.setattr(pipeline, "check", lambda *a, **kw: Attempt("translator", "{}", "verified"))
    assert evaluate.main() == 0
    rows = [json.loads(line) for line in path.read_text().splitlines()]
    assert [(r["model"], r["calls"], r["settings"]["seed"]) for r in rows] == [
        ("a", 1, 42), ("b", 3, 42), ("a", 1, 43), ("b", 3, 43)
    ]
    with pytest.raises(SystemExit):
        evaluate.main()
    assert len(path.read_text().splitlines()) == 4
