from dafny_agents.agents.messages import AttemptSummary, DiagnosticView, FuzzFailureView
from dafny_agents.agents.prompting import (
    CONTRACT_TITLE,
    SYSTEM_PREAMBLE,
    bounded,
    render_candidate,
    render_contract,
    render_diagnostics,
    render_fuzz_failures,
    render_history,
    render_json_example,
    render_sections,
)
from dafny_agents.agents.schemas import TranslatorResponse
from dafny_agents.safeguards.specification import FrozenSpecification


def test_preamble_states_the_shared_rules_and_mentions_json():
    assert "json" in SYSTEM_PREAMBLE
    for rule in ("Dafny 4.11", "single standalone method", "assume", "{:extern}", "attributes"):
        assert rule in SYSTEM_PREAMBLE


def test_render_sections_uses_title_lines_and_skips_empty_bodies():
    text = render_sections([("Requirements", "Sum it.\n"), ("Diagnostics", None), ("Notes", "  "),
                            ("Candidate", "body")])
    assert text == "Requirements\nSum it.\n\nCandidate\nbody\n"


def test_bounded_respects_bytes_and_characters():
    assert bounded("abc", 10) == "abc"
    out = bounded("€" * 1000, 100)
    assert len(out.encode()) <= 100
    out.encode().decode()  # a whole number of characters


def test_render_candidate_and_json_example():
    assert render_candidate("method M() {}\n") == "candidate.dfy\n```dafny\nmethod M() {}\n```"
    example = render_json_example(TranslatorResponse.EXAMPLE)
    assert "json object" in example and TranslatorResponse.EXAMPLE.strip() in example


def test_render_diagnostics_shows_location_category_and_source_line():
    views = [
        DiagnosticView(5, 2, "postcondition", "a postcondition could not be proved", "  return r;"),
        DiagnosticView(None, None, "tool", "solver crashed", None),
    ]
    assert render_diagnostics(views) == (
        "1. candidate.dfy line 5, column 3 [postcondition]: a postcondition could not be proved\n"
        "   5 |   return r;\n"
        "2. candidate.dfy [tool]: solver crashed"
    )
    assert render_diagnostics([]) == "(none)"


def test_render_diagnostics_is_limited_and_bounded():
    views = [DiagnosticView(n, 0, "assertion", "x" * 500, None) for n in range(1, 30)]
    text = render_diagnostics(views, limit=4)
    assert text.count("[assertion]") == 4 and "25 more diagnostics not shown" in text
    assert len(render_diagnostics(views, limit=30, max_bytes=1000).encode()) <= 1000


def test_render_fuzz_failures_shows_arguments_exactly_and_limits_count():
    failures = [
        FuzzFailureView(([3, -1, 7], 7), 5, "wrong_result", "any index i with a[i] == key, or -1"),
        FuzzFailureView(([],), None, "runtime_error", "the maximum element"),
        FuzzFailureView(((1, 2),), None, "timeout", "r"),
        FuzzFailureView(("s",), None, "timeout", "r"),
    ]
    text = render_fuzz_failures(failures)
    assert text.startswith(
        "1. arguments: ([3, -1, 7], 7)\n"
        "   observed: 5 (wrong_result)\n"
        "   expected: any index i with a[i] == key, or -1\n"
        "2. arguments: ([],)\n"
        "   observed: no value (runtime_error)"
    )
    assert "4. arguments" not in text and "1 more failing cases not shown" in text
    assert render_fuzz_failures(failures, limit=1).count("arguments:") == 1
    assert render_fuzz_failures([]) == "(none)"


def test_render_history_keeps_order_and_drops_the_oldest():
    history = [AttemptSummary(f"method P{n}() {{}}", f"feedback {n}") for n in range(1, 6)]
    text = render_history(history, limit=3)
    assert text.index("Your proposal 3") < text.index("Your proposal 4") < text.index("Your proposal 5")
    assert "Your proposal 2" not in text
    assert text.startswith("(2 earlier attempts not shown)")
    assert "feedback 5" in text and "method P5() {}" in text
    assert render_history([AttemptSummary(None, "The reply was empty.")]) == (
        "Your proposal 1\n(no program)\nFeedback\nThe reply was empty.")
    assert render_history([]) == "(none)"


def test_render_history_respects_its_byte_budget():
    history = [AttemptSummary("p" * 4000, "f" * 2000) for _ in range(3)]
    text = render_history(history, max_bytes=7000)
    assert len(text.encode()) <= 7000
    assert "Your proposal 3" in text and "Your proposal 1" not in text


def test_render_contract_shows_helpers_signature_and_clauses_only():
    frozen = FrozenSpecification(
        method_name="LinearSearch",
        signature="method LinearSearch(a: array<int>, key: int) returns (index: int)",
        clauses=(
            ("requires", "requires Sorted(a[..])"),
            ("ensures", "ensures -1 <= index < a.Length"),
            ("ensures", "ensures 0 <= index ==> a[index] == key\n    // keep this comment"),
        ),
        dependencies=(
            ("Sorted",
             "predicate Sorted(s: seq<int>)\n{\n  forall i, j :: 0 <= i < j < |s| ==> s[i] <= s[j]\n}"),
        ),
        sha256="ab" * 32,
    )
    assert render_contract(frozen) == (
        f"{CONTRACT_TITLE}\n```dafny\n"
        "predicate Sorted(s: seq<int>)\n{\n  forall i, j :: 0 <= i < j < |s| ==> s[i] <= s[j]\n}\n\n"
        "method LinearSearch(a: array<int>, key: int) returns (index: int)\n"
        "  requires Sorted(a[..])\n"
        "  ensures -1 <= index < a.Length\n"
        "  ensures 0 <= index ==> a[index] == key\n    // keep this comment\n"
        "```"
    )
    assert "ab" * 32 not in render_contract(frozen)


def test_render_contract_without_clauses_or_helpers_and_inside_sections():
    frozen = FrozenSpecification("M", "method M()", (), (), "0" * 64)
    assert render_contract(frozen) == f"{CONTRACT_TITLE}\n```dafny\nmethod M()\n```"
    text = render_sections([("Contract", render_contract(frozen))])
    assert text == f"Contract\n{CONTRACT_TITLE}\n```dafny\nmethod M()\n```\n"
    for fragment in ("/", "\\", ".dfy", "sha256"):
        assert fragment not in render_contract(frozen)
