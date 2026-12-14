import json
import shutil
from pathlib import Path

import pytest

from dafny_agents.safeguards import check_specification, freeze_specification


pytestmark = [
    pytest.mark.dafny_integration,
    pytest.mark.skipif(shutil.which("dafny") is None, reason="Dafny is not on PATH"),
]
ROOT = Path(__file__).resolve().parents[2]
MANIFEST = json.loads((ROOT / "evaluation/benchmark_manifest.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("benchmark", MANIFEST["benchmarks"], ids=lambda benchmark: benchmark["id"])
def test_benchmark_variants_keep_the_reviewed_contract(benchmark):
    variants = [ROOT / variant["implementation"] for variant in benchmark["variants"]]
    verified = next(path for path in variants if path.stem == "verified")
    original = verified.read_text(encoding="utf-8")
    frozen = freeze_specification(original)

    if benchmark["id"] in ("array_max", "linear_search"):
        assert any("forall" in clause for kind, clause in frozen.clauses if kind == "ensures")
    if benchmark["id"] == "array_max":
        assert any("exists" in clause for _, clause in frozen.clauses)
    if benchmark["id"] == "linear_search":
        assert any("::\n" in clause for _, clause in frozen.clauses)

    for path in variants:
        result = check_specification(frozen, path.read_text(encoding="utf-8"))
        assert result.preserved, (path.name, result)


def test_parser_accepts_body_edits_and_rejects_resolution_errors():
    original = """ghost predicate Allowed(x: int) { x > 0 }
function Identity(x: int): int { x }
method SetFirst(values: array<int>, x: int) returns (r: int)
  requires values.Length > 0 &&
    Allowed(x)
  modifies values
  ensures r == Identity(x)
  ensures forall pos {:trigger values[pos]} ::
    0 <= pos < values.Length ==> values[pos] == old(values[pos])
{ r := x; }
"""
    frozen = freeze_specification(original)
    assert check_specification(frozen, original.replace("r := x;", "assert x > 0; r := x;")).preserved
    changed = check_specification(frozen, original.replace("x > 0 }", "x >= 0 }"))
    assert changed.changes == ("dependency:Allowed",)

    malformed = check_specification(frozen, original.replace("r := x;", "r := Missing;"))
    assert not malformed.preserved and "Missing" in malformed.error
    bodyless = check_specification(frozen, "method {:axiom} M() ensures 0 in {0}")
    assert not bodyless.preserved and "declaration bodies" in bodyless.error
