"""Guardrails for the one-method repair tasks."""

import shutil
from pathlib import Path

import pytest

from dafny_agents.pipeline import Problem, check
from dafny_agents.safeguards import check_integrity, executable_fingerprint, validate_body


@pytest.mark.parametrize("name", ["max_integer", "array_max", "linear_search"])
def test_local_variants(name):
    folder = Path("benchmarks") / name
    programs = {}
    for path in folder.glob("*.dfy"):
        if path.stem != "signature":
            source = path.read_text()
            check_integrity(source)
            programs[path.stem] = executable_fingerprint(source)

    assert programs["verified"] != programs["buggy"]
    if "incomplete" in programs:
        assert programs["verified"] == programs["incomplete"]


@pytest.mark.parametrize("body", [
    "", "not a block",
    "{} method Extra() {}", "{} {}", "{ method Nested() {} }", "{ ] }", "{ ( }",
    "{ /* missing end }", '{ var x := "missing end; }', "{ {:verify false} }",
])
def test_body_boundary(body):
    with pytest.raises(ValueError):
        validate_body(body)


@pytest.mark.parametrize("shortcut", [
    "assume false;", "expect false;", "print 0;", "decreases /* gap */ *",
    "{:verify false}", "@IsolateAssertions", "include \"extra.dfy\"", "lemma Cheat()",
    "extern", "module M", "var café := 1;",
])
def test_reject_proof_shortcuts(shortcut):
    with pytest.raises(ValueError):
        check_integrity("method M() { " + shortcut + " }")


def test_ignore_comments_but_keep_literal_values():
    body = '''{ /* } /* assume */ */ var s := "print }"; // expect false;
    }'''
    validate_body(body)
    check_integrity(body)
    assert executable_fingerprint(body) == executable_fingerprint('{ var s := "print }"; }')
    assert executable_fingerprint(body) != executable_fingerprint('{ var s := "other"; }')


def test_proof_edits_preserve_guard_and_body():
    plain = "while i < n { i := i + 1; }"
    proof = "while i < n invariant i <= n decreases n-i { assert i<n; i := i + 1; }"
    expected = executable_fingerprint(plain)
    assert executable_fingerprint(proof) == expected
    for edit in ("i <= n", "i != n"):
        assert executable_fingerprint(proof.replace("i < n", edit)) != expected
    assert executable_fingerprint(proof.replace("+ 1", "+ 2")) != expected
    assert executable_fingerprint(proof.replace("assert i<n;", "assert i<n by {}")) != expected


def test_set_literals_inside_assertions():
    code = "assert a == {i} + {};\na := a + {i};"
    assert executable_fingerprint(code) == executable_fingerprint("a := a + {i};")


@pytest.mark.dafny_integration
@pytest.mark.skipif(not shutil.which("dafny"), reason="Dafny is not on PATH")
@pytest.mark.parametrize("statement", [
    "var i := 0; while i < 5 invariant i <= 5",
    "forall i | 0 <= i < 5 ensures true",
])
def test_dafny_rejects_missing_statement_bodies(statement):
    problem = Problem("example", "", "method M()")
    source = problem.contract + " { " + statement + " }"
    attempt = check(problem, source, "input", execute=False, count=0, seed=42)
    assert attempt.status == "invalid"
    assert "no body" in attempt.feedback
