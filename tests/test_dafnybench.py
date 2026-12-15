import json
import shutil

import pytest

import prepare_dafnybench as db
from dafny_agents.fuzzing.fuzzer import DAFNYBENCH_ORACLES, inputs
from dafny_agents.pipeline import Attempt, load_suite, prompt, propose


HEADER = "method TimesTwo(x: nat) returns (y: nat)\n  ensures y == x * 2"
BODY = """
{
  var i := 0;
  y := 0;
  while i < x
    invariant i <= x
    invariant y == 2 * i
  {
    y := y + 2;
    i := i + 1;
  }
}"""
RECORD = dict(test_ID="123", test_file="demo.dfy", ground_truth=HEADER + BODY,
              hints_removed=HEADER + BODY.replace("    invariant y == 2 * i\n", ""))


def test_reject_changed_contract_code_or_noop():
    for changed in [RECORD["ground_truth"], RECORD["hints_removed"].replace("y + 2", "y + 1"),
                    RECORD["hints_removed"].replace("x * 2", "0"), RECORD["hints_removed"] + " method B() {}"]:
        assert db.pair(dict(RECORD, hints_removed=changed)) is None


def test_proof_task_locks_code_and_hides_answer(tmp_path):
    path = tmp_path / "prepared.jsonl"
    row = db.pair(RECORD)
    path.write_text(json.dumps(row))
    problem, = load_suite(path, "incomplete")
    assert problem.test_id == "123"
    text = prompt(problem, "prover")
    assert "invariant y ==" not in text and problem.initial in text and row["sha256"] not in text
    for previous in (None, Attempt("prover", "", "invalid")):
        result = propose(problem, lambda _: "{ y := 2 * x; }", previous)
        assert result.status == "rejected" and result.role == "prover"
    for task in ("translate", "buggy"):
        with pytest.raises(ValueError):
            load_suite(path, task)
    with pytest.raises(ValueError):
        load_suite(path, "incomplete", execute=True)


@pytest.mark.parametrize("name", DAFNYBENCH_ORACLES)
def test_generated_inputs_meet_preconditions(name):
    cases = inputs(name, 12, 42)
    assert cases == inputs(name, 12, 42)
    for args in cases:
        if name == "Clover_binary_search":
            assert args[0] == sorted(args[0])
        elif name in {"Clover_cal_sum", "Clover_integer_square_root"}:
            assert args[0] >= 0
        elif name in {"Clover_min_array", "Clover_max_array"}:
            assert args[0]


def test_only_real_proof_failures_count(monkeypatch):
    for status in ("invalid", "verified", "tool_error"):
        outcomes = iter(["verified", status])
        monkeypatch.setattr(db, "check", lambda *a, **kw: Attempt("input", "", next(outcomes)))
        assert db.validate(db.pair(RECORD), False)[1] is None


@pytest.mark.dafny_integration
@pytest.mark.skipif(not shutil.which("dafny"), reason="Dafny is not on PATH")
def test_proof_repair_with_real_dafny(tmp_path):
    status, row = db.validate(db.pair(RECORD), False)
    assert status == "accepted"
    path = tmp_path / "prepared.jsonl"
    path.write_text(json.dumps(row))
    problem, = load_suite(path, "incomplete")
    result = propose(problem, lambda _: BODY, execute=False, count=0, seed=42)
    assert result.status == "verified", result
