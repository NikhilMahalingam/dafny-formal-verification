"""Unit tests for the proof-integrity safeguard and the executable fingerprint (06.1)."""

from pathlib import Path

import pytest

from dafny_agents.safeguards import check_integrity, executable_fingerprint

BENCHMARKS = Path(__file__).resolve().parents[1] / "benchmarks"
BENCHMARK_IDS = sorted(path.parent.name for path in BENCHMARKS.glob("*/verified.dfy"))
VARIANTS = [
    pytest.param(benchmark, variant, id=f"{benchmark}-{variant}")
    for benchmark in BENCHMARK_IDS
    for variant in ("verified", "buggy", "incomplete")
    if (BENCHMARKS / benchmark / f"{variant}.dfy").is_file()
]
WITH_INCOMPLETE = [name for name in BENCHMARK_IDS if (BENCHMARKS / name / "incomplete.dfy").is_file()]
WITH_BUGGY = [name for name in BENCHMARK_IDS if (BENCHMARKS / name / "buggy.dfy").is_file()]

LOOP = """method Sum(n: nat) returns (total: nat)
  ensures total == n * (n + 1) / 2
{{
  total := 0;
  var i := 0;
  while i < n
{annotations}
  {{
    i := i + 1;
    total := total + i;
  }}
}}
"""


GUARDLESS = """method M(n: int) {
  var i := 0;
  while
    invariant i <= n || n < 0
    decreases if i <= n then n - i else 0
  {
    case i < n => i := i + 1;
  }
}
"""


def _benchmark(name: str, variant: str) -> str:
    return (BENCHMARKS / name / f"{variant}.dfy").read_text(encoding="utf-8")


def _loop(*annotations: str) -> str:
    return LOOP.format(annotations="\n".join(f"    {line}" for line in annotations))


def _violations(source: str) -> tuple[str, ...]:
    result = check_integrity(source)
    assert result.ok == (not result.violations)
    return result.violations


def test_benchmarks_are_found():
    assert BENCHMARK_IDS and WITH_INCOMPLETE and WITH_BUGGY


@pytest.mark.parametrize(("benchmark", "variant"), VARIANTS)
def test_benchmark_sources_pass_integrity(benchmark, variant):
    assert _violations(_benchmark(benchmark, variant)) == ()


# Forbidden constructs ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("method M() {\n  assume false;\n}", "assume statement at 2:3"),
        ("method M() {\n  expect 1 == 1;\n}", "expect statement at 2:3"),
        ("method M() {\n  print 1;\n}", "print statement at 2:3"),
        ("method {:verify false} M() { }", "attribute {:verify false} at 1:8"),
        ("lemma {:axiom} L() ensures false { }", "attribute {:axiom} at 1:7"),
        ("method {:extern} M() { }", "attribute {:extern} at 1:8"),
        ("method {:only} M() { }", "attribute {:only} at 1:8"),
        ("method M() { assert {:split_here} true; }", "attribute {:split_here} at 1:21"),
        ("@IsolateAssertions\nmethod M() { }", "attribute @IsolateAssertions at 1:1"),
        ("method M() decreases * { }", "decreases * at 1:12"),
        ("method M() { while true decreases * { } }", "decreases * at 1:25"),
        ("method M() { while true decreases {:x} * { } }", "decreases * at 1:25"),
        ('include "other.dfy"\nmethod M() { }', "include directive at 1:1"),
        ("import opened Lib\nmethod M() { }", "import declaration at 1:1"),
        ("module A { }", "module declaration at 1:1"),
        ("class C { }", "class declaration at 1:1"),
        ("trait T { }", "trait declaration at 1:1"),
        ("iterator I() { }", "iterator declaration at 1:1"),
        ("method M() { var extern := 1; }", "extern declaration at 1:18"),
        ("method M() { var café := 1; }", "non-ASCII identifier at 1:21"),
        ("method M() { }", "non-ASCII character at 1:13"),
        ("method M() { /* open /* nested */ ", "unterminated block comment at 1:14"),
        ('method M() { var s := "open; }', "unterminated string or character literal at 1:23"),
        ("method M() { var x := (1; }", "unbalanced delimiter '}' at 1:27"),
    ],
)
def test_forbidden_construct_is_reported(source, expected):
    assert expected in _violations(source)


def test_violations_are_ordered_and_path_free():
    source = "method M() {\n  print 1;\n  assume false;\n}\n"
    assert _violations(source) == ("print statement at 2:3", "assume statement at 3:3")


def test_crlf_positions():
    source = "method M() {\r\n  var x := 1;\r\n  assume x == 1;\r\n}\r\n"
    assert _violations(source) == ("assume statement at 3:3",)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("lemma Cheat() ensures false", "lemma Cheat without a body at 1:1"),
        ("method M() returns (r: int) ensures r == 0", "method M without a body at 1:1"),
        ("function F(x: int): int", "function F without a body at 1:1"),
        ("predicate P(x: int)\nmethod M() { }", "predicate P without a body at 1:1"),
        ("ghost function method G(): int ensures G() == 1", "function G without a body at 1:7"),
        ("twostate lemma T() ensures true", "lemma T without a body at 1:10"),
        ("least predicate Q(x: int)", "predicate Q without a body at 1:7"),
        ("lemma {:axiom} A()", "lemma A without a body at 1:1"),
        # Displays inside clauses are not bodies.
        ("lemma L(s: set<int>) ensures s == {1, 2}", "lemma L without a body at 1:1"),
        ("lemma L(s: seq<int>) ensures s == [1, 2]", "lemma L without a body at 1:1"),
        ("lemma L(s: multiset<int>) ensures s == multiset{1}", "lemma L without a body at 1:1"),
        ("lemma L(s: set<int>) requires s > {1} ensures true", "lemma L without a body at 1:1"),
        ("lemma L(b: bool) ensures if b then {1} == {1} else true", "lemma L without a body at 1:1"),
        ("lemma L()\n  ensures false\nmethod M() { }", "lemma L without a body at 1:1"),
        ("datatype D = A { function F(): int ensures false }", "function F without a body at 1:18"),
    ],
)
def test_bodyless_declaration_is_reported(source, expected):
    assert expected in _violations(source)


@pytest.mark.parametrize(
    "source",
    [
        "lemma L(s: set<int>) ensures s == {1, 2} { }",
        "lemma L(s: multiset<int>) ensures s == multiset{1} { }",
        "function F(): set<int> { {1} }",
        "function F(): int reads * { 1 }",
        "function method F(): int { 1 }",
        "function F(x: int): int { x } by method { return x; }",
        "predicate Positive(s: seq<int>) { forall i :: 0 <= i < |s| ==> s[i] > 0 }",
        "lemma L(x: int) ensures x == x\n{\n}",
        "method M() returns (r: int)\n  ensures r == 0\n  decreases 3\n{\n  r := 0;\n}",
        "datatype D = A | B { predicate IsA() { this.A? } }",
        "lemma L(o: int) ensures match o { case 0 => true case _ => true } { }",
    ],
)
def test_declarations_with_bodies_pass(source):
    assert _violations(source) == ()


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            "method M() {\n  var i := 0;\n  while i < 3\n    invariant i <= 3\n  i := 3;\n}",
            "while loop without a body at 3:3",
        ),
        ("method M() { var i := 0; while i < 3 invariant i <= 3 }", "while loop without a body at 1:26"),
        ("method M() { var i := 0; while i < 3 invariant i <= 3 if i == 0 { } }", "while loop without"),
        ("method M() { for i := 0 to 3 invariant true }", "for loop without a body at 1:14"),
        ("method M() { forall i | 0 <= i < 3 ensures true }", "forall statement without a body at 1:14"),
        (
            "function F(x: int): int { forall y | y > 0 ensures y > 0 x }",
            "forall statement without a body at 1:27",
        ),
        ("method M() { assert true by; }", "assert ... by without a block at 1:26"),
        ("method M(s: set<int>) { while {} == s invariant true }", "while loop without a body at 1:25"),
    ],
)
def test_bodyless_loop_or_proof_statement_is_reported(source, expected):
    assert any(item.startswith(expected) for item in _violations(source))


@pytest.mark.parametrize(
    "source",
    [
        _loop("invariant i <= n", "invariant total == i * (i + 1) / 2", "decreases n - i"),
        _loop("invariant i in {0, 1} || i >= 0", "invariant [i, n][0] <= n"),
        _loop("invariant i <= |[1, 2]| + n"),
        "method M(s: seq<int>) { var i := 0; while i < |s| invariant i <= |s| { i := i + 1; } }",
        "method M() { var i := 0; while i < 3 { i := i + 1; } }",
        "method M() { for i := 0 to 3 invariant true { } }",
        "method M(s: set<int>) { while {} == s { } }",
        GUARDLESS,
        "method M() { var a := new int[3]; forall i | 0 <= i < 3 { a[i] := 0; } }",
        "method M() { assert true by { assert 1 == 1; } }",
        "function F(x: int): int { forall y | y > 0 ensures y > 0 { } x }",
        "method M() { ghost var s := set y | y in {1, 2} :: y; assert forall z :: z in s ==> z > 0; }",
    ],
)
def test_loops_and_proof_statements_with_blocks_pass(source):
    assert _violations(source) == ()


@pytest.mark.parametrize(
    "source",
    [
        "// assume false; print 1; {:verify false} lemma X() ensures false\nmethod M() { }",
        "/* assume false; /* nested print */ expect true; @Attr */\nmethod M() { }",
        'method M() { var s := "assume false; print {:verify false} decreases * class"; }',
        'method M() { var s := @"verbatim ""assume"" print\nmodule {:extern}"; }',
        "method M() { var c := 'a'; var d := '\\''; }",
        'method M() { var s := "café"; } // été',
        "method M() { var assumed := 1; var printer := assumed; var expected' := printer; }",
    ],
)
def test_comments_and_literals_do_not_trigger(source):
    assert _violations(source) == ()


# Executable fingerprint ----------------------------------------------------------------------------------


@pytest.mark.parametrize("benchmark", WITH_INCOMPLETE)
def test_incomplete_and_verified_fingerprints_are_equal(benchmark):
    assert executable_fingerprint(_benchmark(benchmark, "incomplete")) == executable_fingerprint(
        _benchmark(benchmark, "verified")
    )


@pytest.mark.parametrize("benchmark", WITH_BUGGY)
def test_buggy_and_verified_fingerprints_differ(benchmark):
    assert executable_fingerprint(_benchmark(benchmark, "buggy")) != executable_fingerprint(
        _benchmark(benchmark, "verified")
    )


def test_fingerprint_keeps_executable_tokens_and_contract():
    tokens = executable_fingerprint(_loop("invariant i <= n", "decreases n - i"))
    assert "invariant" not in tokens
    assert tokens.count("decreases") == 0
    assert ("while", "i", "<", "n", "{") == tokens[tokens.index("while"):tokens.index("while") + 5]
    assert "ensures" in tokens and "total" in tokens


def test_reordering_invariants_keeps_fingerprint():
    first = _loop("invariant i <= n", "invariant total == i * (i + 1) / 2", "decreases n - i")
    second = _loop("decreases n - i", "invariant total == i * (i + 1) / 2", "invariant i <= n")
    assert executable_fingerprint(first) == executable_fingerprint(second) == executable_fingerprint(_loop())


def test_comments_and_whitespace_do_not_change_fingerprint():
    plain = _loop("invariant i <= n")
    noisy = "// header\n" + plain.replace("total := 0;", "total   :=\n\t0 ; /* /* nested */ */")
    assert executable_fingerprint(noisy) == executable_fingerprint(plain)


def test_nested_braces_inside_invariants():
    nested = _loop("invariant forall k | k in {1, 2} :: k in (set j | j in {1, 2, 3} && j > 0)")
    assert executable_fingerprint(nested) == executable_fingerprint(_loop())


def test_set_and_sequence_literals_in_annotations():
    annotated = _loop("invariant i in {0, 1} || i >= 0", "invariant [i, n][0] <= n", "decreases [n - i][0]")
    assert executable_fingerprint(annotated) == executable_fingerprint(_loop())


def test_set_display_at_end_of_invariant_is_not_the_body():
    annotated = _loop("invariant {i} <= {i, n} + {}")
    assert executable_fingerprint(annotated) == executable_fingerprint(_loop())
    assert "+" in executable_fingerprint(annotated)  # the body `total := total + i` survived


def test_statement_right_after_annotation_without_newline():
    one_line = (
        "method M() { var i := 0; assert i == 0; i := 1; while i < 3 invariant i <= 3 { i := i + 1; } }"
    )
    bare = "method M() { var i := 0; i := 1; while i < 3 { i := i + 1; } }"
    assert executable_fingerprint(one_line) == executable_fingerprint(bare)
    changed = one_line.replace("assert i == 0; i := 1;", "assert i == 0; i := 2;")
    assert executable_fingerprint(changed) != executable_fingerprint(bare)


def test_assert_with_semicolon_inside_nested_expression():
    with_let = "method M() { assert (var x := 1; x) == 1; var y := 2; }"
    with_bare_let = "method M() { assert var x := 1; x == 1; var y := 2; }"
    bare = "method M() { var y := 2; }"
    assert executable_fingerprint(with_let) == executable_fingerprint(bare)
    assert executable_fingerprint(with_bare_let) == executable_fingerprint(bare)


def test_assert_by_changes_fingerprint():
    plain = "method M() { var x := 1; assert x == 1; }"
    by_block = "method M() { var x := 1; assert x == 1 by { ghost var n := 1; assert n == 1; } }"
    assert executable_fingerprint(plain) == executable_fingerprint("method M() { var x := 1; }")
    assert executable_fingerprint(by_block) != executable_fingerprint(plain)
    assert "by" in executable_fingerprint(by_block)


def test_proof_block_hidden_in_annotation_changes_fingerprint():
    in_assert = "method M() { var x := 1; assert (assert x == 1 by { ghost var n := 1; } x) == 1; }"
    in_invariant = _loop("invariant (assert true by { ghost var m := 0; } i <= n)")
    forall_in_assert = "method M() { assert (forall y | y > 0 ensures y > 0 { } true); }"
    assert executable_fingerprint(in_assert) != executable_fingerprint("method M() { var x := 1; }")
    assert executable_fingerprint(in_invariant) != executable_fingerprint(_loop())
    assert executable_fingerprint(forall_in_assert) != executable_fingerprint("method M() { }")


def test_method_level_clauses_are_not_erased():
    first = "method M(n: nat) decreases n { }"
    second = "method M(n: nat) decreases n + 1 { }"
    assert executable_fingerprint(first) != executable_fingerprint(second)
    assert "decreases" in executable_fingerprint(first)


def test_loop_modifies_clause_is_kept():
    source = "method M(a: array<int>) modifies a { while false modifies a invariant true { } }"
    tokens = executable_fingerprint(source)
    assert tokens.count("modifies") == 2 and "invariant" not in tokens


def test_loop_guard_and_body_changes_are_detected():
    assert executable_fingerprint(_loop().replace("i < n", "i <= n")) != executable_fingerprint(_loop())
    assert executable_fingerprint(_loop().replace("i + 1;", "i + 2;")) != executable_fingerprint(_loop())


def test_ambiguous_brace_in_annotation_is_not_erased():
    # A `{` after a type-closing `>` might be the loop body; erasing up to a later block would hide it.
    hidden = "method M(c: bool) { var e := {}; while c invariant e is set<int> { print 1; } { } }"
    honest = "method M(c: bool) { var e := {}; while c { } }"
    assert executable_fingerprint(hidden) != executable_fingerprint(honest)
    bare_type = "method M(c: bool, e: set<int>) { var x := 0; while c invariant e is set { x := 1; } { } }"
    bare_honest = "method M(c: bool, e: set<int>) { var x := 0; while c { } }"
    assert executable_fingerprint(bare_type) != executable_fingerprint(bare_honest)
    as_multiset = "method M(c: bool, e: int) { while c invariant e as multiset { } { } }"
    assert "invariant" in executable_fingerprint(as_multiset)


def test_guardless_loop_annotations_are_erased():
    bare = GUARDLESS.replace("    invariant i <= n || n < 0\n", "").replace(
        "    decreases if i <= n then n - i else 0\n", ""
    )
    assert executable_fingerprint(GUARDLESS) == executable_fingerprint(bare)
    assert "case" in executable_fingerprint(GUARDLESS)


def test_malformed_source_does_not_raise():
    broken = "method M() { /* never closed"
    assert executable_fingerprint(broken) == executable_fingerprint(broken)
    assert executable_fingerprint(broken) != executable_fingerprint("method M() { (( }")
