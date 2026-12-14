from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from dafny_agents._dafny_process import ProcessResult
from dafny_agents.safeguards import SpecificationError, check_specification, freeze_specification
from dafny_agents.safeguards import specification


ROOT = Path(__file__).resolve().parents[1]
ORIGINAL = """ghost predicate Allowed(n: int)
{
  0 <= n
}

function Identity(n: int): int
{
  n
}

method Update(values: array<int>, n: int) returns (r: int)
  requires
    0 <= n &&
    n < values.Length
  requires Allowed(n)
  modifies values
  ensures r == Identity(n)
  ensures forall pos {:trigger values[pos]} ::
    0 <= pos < values.Length ==> values[pos] == old(values[pos])
  decreases n
{
  r := n;
}
"""


@pytest.fixture
def frozen(monkeypatch):
    # This fixture already follows Dafny's parsed layout. Live tests exercise the real printer.
    monkeypatch.setattr(specification, "_parsed_source", lambda source: source)
    return freeze_specification(ORIGINAL)


def test_freeze_captures_signature_multiline_clauses_and_dependencies(frozen):
    assert frozen.method_name == "Update"
    assert frozen.signature == "method Update(values: array<int>, n: int) returns (r: int)"
    assert [kind for kind, _ in frozen.clauses] == [
        "requires", "requires", "modifies", "ensures", "ensures", "decreases",
    ]
    assert frozen.clauses[0][1] == "requires\n    0 <= n &&\n    n < values.Length"
    assert frozen.clauses[4][1] == (
        "ensures forall pos {:trigger values[pos]} ::\n"
        "    0 <= pos < values.Length ==> values[pos] == old(values[pos])"
    )
    assert dict(frozen.dependencies) == {
        "Allowed": "ghost predicate Allowed(n: int)\n{\n  0 <= n\n}",
        "Identity": "function Identity(n: int): int\n{\n  n\n}",
    }
    assert len(frozen.sha256) == 64
    assert frozen.sha256 == freeze_specification(ORIGINAL).sha256
    with pytest.raises(FrozenInstanceError):
        frozen.signature = "method Changed()"


@pytest.mark.parametrize(("benchmark", "name", "kinds"), [
    ("max_integer", "MaxInteger", ("ensures", "ensures", "ensures")),
    ("array_max", "ArrayMax", ("requires", "ensures", "ensures")),
    ("linear_search", "LinearSearch", ("ensures", "ensures")),
])
def test_extracts_repository_contracts(monkeypatch, benchmark, name, kinds):
    monkeypatch.setattr(specification, "_parsed_source", lambda source: source)
    source = (ROOT / "benchmarks" / benchmark / "verified.dfy").read_text(encoding="utf-8")
    reviewed = freeze_specification(source)
    assert reviewed.method_name == name
    assert tuple(kind for kind, _ in reviewed.clauses) == kinds


def test_allows_editing_existing_invariants_and_loop_measures(monkeypatch):
    monkeypatch.setattr(specification, "_parsed_source", lambda source: source)
    source = (ROOT / "benchmarks/array_max/verified.dfy").read_text(encoding="utf-8")
    candidate = source.replace("invariant 1 <=", "invariant 0 <=").replace(
        "decreases values.Length - nextIndex", "decreases values.Length - nextIndex + 1",
    )
    assert check_specification(freeze_specification(source), candidate).preserved


@pytest.mark.parametrize("body", [
    "r := n;",
    "if n < 1 { r := 0; } else { r := n; }",
    "r := 0; while r < n invariant 0 <= r <= n decreases n - r { r := r + 1; }",
    "assert n >= 0; r := n;",
    "/* { /* nested } */ requires false */ var marker := \"include } ensures false\"; r := n;",
    'var message := @"literal ""{ }"" and include"; var brace := \'}\'; r := n;',
])
def test_accepts_body_and_proof_changes(frozen, body):
    candidate = ORIGINAL.replace("  r := n;", f"  {body}")
    result = check_specification(frozen, candidate)
    assert result.preserved and result.error is None and result.changes == ()
    assert frozen.sha256 == freeze_specification(candidate).sha256


@pytest.mark.parametrize(("old", "new", "component"), [
    ("  ensures r == Identity(n)\n", "", "ensures"),
    ("ensures r == Identity(n)", "ensures true", "ensures"),
    ("requires Allowed(n)", "requires Allowed(n) && n > 0", "requires"),
    ("method Update", "method Adjust", "signature"),
    ("returns (r: int)", "returns (r: nat)", "signature"),
    ("modifies values", "modifies values, values", "modifies"),
    ("decreases n", "decreases n + 1", "decreases"),
    ("  0 <= n\n}", "  0 < n\n}", "dependency:Allowed"),
    ("  n\n}", "  n + 1\n}", "dependency:Identity"),
])
def test_reports_protected_changes(frozen, old, new, component):
    assert old in ORIGINAL
    result = check_specification(frozen, ORIGINAL.replace(old, new, 1))
    assert not result.preserved and result.error is None
    assert result.changes == (component,)


def test_rejects_top_level_declarations_and_ambiguous_or_malformed_sources(frozen):
    for candidate in (
        f'include "other.dfy"\n{ORIGINAL}',
        f"module Scope {{\n{ORIGINAL}\n}}",
        f"{ORIGINAL}method Second()\n{{\n}}",
        f"{ORIGINAL}const extra := 1",
        "method Bodyless() ensures true",
        "method {:axiom} Bodyless() ensures 0 in {0}",
        "method Broken() {",
        'method Broken() { var text := "missing end\n} "',
        f"{ORIGINAL}/* unclosed",
    ):
        with pytest.raises(SpecificationError):
            freeze_specification(candidate)
        result = check_specification(frozen, candidate)
        assert not result.preserved and result.error


def test_rejects_a_loop_with_termination_disabled(frozen):
    candidate = ORIGINAL.replace("  r := n;", "  while true decreases {:example} /* note */ * { }\n  r := n;")
    result = check_specification(frozen, candidate)
    assert not result.preserved and "decreases *" in result.error


def test_reports_resolution_errors_and_cleans_parser_files(monkeypatch):
    files = []

    def run(arguments, *, timeout):
        assert arguments[:2] == ["resolve", "--print"] and timeout > 0
        files.extend(map(Path, arguments[2:]))
        assert files[1].read_text(encoding="utf-8") == ORIGINAL
        return ProcessResult(2, 0.1, stdout="Dafny reported a resolution error")

    monkeypatch.setattr(specification, "run_dafny", run)
    with pytest.raises(SpecificationError, match="Dafny reported a resolution error"):
        freeze_specification(ORIGINAL)
    assert not files[0].parent.exists()
