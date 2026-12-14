"""Prover agent (06.3) with FakeProvider: prompt sections, diagnostics, history, parsing, hints."""

import json
import re
from pathlib import Path

import pytest

from dafny_agents.agents.base import AgentStatus
from dafny_agents.agents.messages import AgentInput, AttemptSummary, DiagnosticView, diagnostics_view
from dafny_agents.agents.prompting import CONTRACT_TITLE, PROMPTING_VERSION, SYSTEM_PREAMBLE
from dafny_agents.agents.prover import (
    DIAGNOSTIC_HINTS,
    EXAMPLE_AFTER,
    EXAMPLE_BEFORE,
    ProverAgent,
    suggest_from_diagnostics,
)
from dafny_agents.agents.schemas import ProverResponse
from dafny_agents.llm.testing import FakeProvider
from dafny_agents.safeguards.integrity import check_integrity, executable_fingerprint
from dafny_agents.safeguards.specification import FrozenSpecification
from dafny_agents.verification.dafny_runner import VerificationResult
from dafny_agents.verification.diagnostics import classify_result

BENCHMARKS = Path(__file__).resolve().parents[2] / "benchmarks"
BENCHMARK_IDS = sorted(path.name for path in BENCHMARKS.iterdir() if path.is_dir())
LEAK_FRAGMENTS = ("benchmarks/", "benchmarks\\", "evaluation/", "evaluation\\", "requirements.md",
                  "verified.dfy", "buggy.dfy", "incomplete.dfy", "buggy_benchmarks", "manifest",
                  "incomplete", "buggy", "dafny-candidate-", "/tmp", "\\Temp", "C:\\")
DFY_NAME = re.compile(r"[\w.-]+\.dfy")

SOURCE = """\
method CountZeros(a: array<int>) returns (count: nat)
  ensures count <= a.Length
{
  count := 0;
  var i := 0;
  while i < a.Length
  {
    if a[i] == 0 {
      count := count + 1;
    }
    i := i + 1;
  }
}
"""
FROZEN = FrozenSpecification(
    method_name="CountZeros",
    signature="method CountZeros(a: array<int>) returns (count: nat)",
    clauses=(("ensures", "ensures count <= a.Length"),),
    dependencies=(),
    sha256="0" * 64,
)
REPLY_PROGRAM = SOURCE.replace(
    "  while i < a.Length\n",
    "  while i < a.Length\n    invariant 0 <= i <= a.Length\n    invariant count <= i\n",
)
REPLY = json.dumps({"program": REPLY_PROGRAM, "notes": "Bounded i and count."})


def _outcome(diagnostics):
    """A structured outcome from Dafny-like JSON lines, with temporary paths in every field."""
    lines = [json.dumps({"type": "diagnostic", "value": {
        "source": "Verifier", "severity": 1, "defaultFormatMessage": message,
        "location": {"filename": f"/tmp/dafny-candidate-abc{index}/candidate.dfy",
                     "range": {"start": {"line": line, "character": 2}}},
    }}) for index, (line, message) in enumerate(diagnostics)]
    lines.append(json.dumps({"type": "status",
                             "value": f"Dafny program verifier finished with 0 verified, "
                                      f"{len(diagnostics)} errors"}))
    return classify_result(VerificationResult(4, 1.0, stdout="\n".join(lines), stderr=""))


DIRTY = (
    (13, r"a postcondition could not be proved; see C:\Users\Jane\AppData\Local\Temp\dafny-candidate-x"
         r"\candidate.dfy(3,1)"),
    (8, "index out of range in /tmp/dafny-candidate-q1/candidate.dfy"),
)


def _task(**changes):
    values = dict(requirements=None, signature=None, candidate_source=SOURCE, frozen_contract=FROZEN,
                  diagnostics=diagnostics_view(_outcome(DIRTY), SOURCE))
    values.update(changes)
    return AgentInput(**values)


def _messages(task=None, **agent_options):
    provider = FakeProvider([REPLY])
    result = ProverAgent(provider, **agent_options).propose(task or _task())
    assert len(provider.requests) == 1
    return result, provider.requests[0].messages


def test_agent_identity_and_prompt_version():
    agent = ProverAgent(FakeProvider([]))
    assert agent.name == "prover" and agent.PROMPT_VERSION == "prover-1"
    assert agent.response_model is ProverResponse
    assert agent.diagnostic_hints is False
    assert agent.prompt_version == f"prover-1+{PROMPTING_VERSION}"
    assert ProverAgent(FakeProvider([]), diagnostic_hints=True).prompt_version == (
        f"prover-1-hints+{PROMPTING_VERSION}")


def test_messages_are_one_system_and_one_user_message():
    _, messages = _messages()
    assert [message.role for message in messages] == ["system", "user"]
    system, user = (message.content for message in messages)
    assert system.startswith(SYSTEM_PREAMBLE)
    for section in ("Your task", "Rules", "How to write the proof", "Example", "Reply format"):
        assert f"\n{section}\n" in system, section
    # The fixed text is the same for every task; the task text lives in the user message.
    _, other = _messages(_task(candidate_source=REPLY_PROGRAM, diagnostics=(), history=()))
    assert other[0].content == system
    assert SOURCE.splitlines()[0] not in system


def test_system_prompt_states_the_rules_and_guidance():
    system = ProverAgent(FakeProvider([])).system_prompt()
    for text in ("invariant", "decreases", "`assert e;`", "`assert e by { ... }`", "ghost variables",
                 "lemmas", "requires, ensures", "executable statement", "hold before the loop starts",
                 "preserved by each iteration", "0 <= i <= a.Length", "already scanned",
                 "non-negative and strictly decrease", '"program"', '"notes"'):
        assert text in system, text


def test_user_message_has_contract_source_and_diagnostics_in_order():
    _, messages = _messages()
    user = messages[1].content
    contract = f"{CONTRACT_TITLE}\n```dafny\n{FROZEN.signature}\n  ensures count <= a.Length\n```"
    assert user.startswith(contract)
    assert f"Program to prove\ncandidate.dfy\n```dafny\n{SOURCE.rstrip()}\n```" in user
    positions = [user.index(title) for title in
                 (CONTRACT_TITLE, "Program to prove", "Dafny diagnostics", "Earlier attempts")]
    assert positions == sorted(positions)
    assert "Earlier attempts\n(none)" in user
    assert user.rstrip().endswith("as one json object.")


def test_diagnostics_quote_the_failing_line_without_temporary_paths():
    _, messages = _messages()
    user = messages[1].content
    assert "candidate.dfy line 13, column 3 [postcondition]: a postcondition could not be proved" in user
    assert "   13 | }" in user
    assert "candidate.dfy line 8, column 3 [bounds]: index out of range" in user
    assert "   8 |     if a[i] == 0 {" in user
    text = "\n".join(message.content for message in messages)
    for fragment in ("dafny-candidate-", "/tmp", "AppData", "Jane", "Temp"):
        assert fragment not in text, fragment
    assert set(DFY_NAME.findall(text)) == {"candidate.dfy"}


def test_no_leak_words_in_the_prompt():
    task = _task(history=(AttemptSummary(REPLY_PROGRAM, DIRTY[0][1]),))
    _, messages = _messages(task, diagnostic_hints=True)
    text = "\n".join(message.content for message in messages)
    for fragment in LEAK_FRAGMENTS:
        assert fragment not in text, fragment
    for benchmark_id in BENCHMARK_IDS:
        assert benchmark_id not in text, benchmark_id
    for name in ("ArrayMax", "LinearSearch", "MaxInteger"):  # the toy example is no benchmark
        assert name not in text, name


def test_history_renders_oldest_first_and_is_bounded():
    history = tuple(
        AttemptSummary(SOURCE.replace("count := 0;", f"count := 0; // attempt {n}"), f"feedback {n}")
        for n in range(1, 6)
    )
    _, messages = _messages(_task(history=history))
    user = messages[1].content
    assert "(2 earlier attempts not shown)" in user
    assert "attempt 1\n" not in user and "attempt 2\n" not in user and "feedback 2" not in user
    positions = [user.index(f"Your proposal {n}\n") for n in (3, 4, 5)]
    assert positions == sorted(positions)
    assert user.index("feedback 3") < user.index("feedback 4") < user.index("feedback 5")


def test_long_history_stays_within_its_byte_budget():
    big = SOURCE + "// " + "x" * 5000 + "\n"
    history = tuple(AttemptSummary(big, "y" * 5000) for _ in range(10))
    _, messages = _messages(_task(history=history))
    assert len(messages[1].content.encode()) < 30_000


def test_valid_reply_is_parsed():
    result, _ = _messages()
    assert result.status is AgentStatus.PROPOSED and result.agent == "prover"
    assert result.response == ProverResponse(program=REPLY_PROGRAM, notes="Bounded i and count.")
    assert result.prompt_version == f"prover-1+{PROMPTING_VERSION}"


def test_fenced_reply_and_fenced_program_are_accepted():
    fenced = json.dumps({"program": f"```dafny\n{REPLY_PROGRAM}```", "notes": "n"})
    result = ProverAgent(FakeProvider([f"```json\n{fenced}\n```"])).propose(_task())
    assert result.status is AgentStatus.PROPOSED
    assert result.response.program == REPLY_PROGRAM


@pytest.mark.parametrize("reply", [
    "not json",
    json.dumps({"program": REPLY_PROGRAM}),
    json.dumps({"program": REPLY_PROGRAM, "notes": "n", "contract": "changed"}),
    json.dumps({"program": "   ", "notes": "n"}),
])
def test_malformed_reply_is_reported(reply):
    result = ProverAgent(FakeProvider([reply])).propose(_task())
    assert result.status is AgentStatus.MALFORMED and result.response is None
    assert result.error


@pytest.mark.parametrize("missing", ["candidate_source", "frozen_contract"])
def test_missing_source_or_contract_is_an_error(missing):
    provider = FakeProvider([REPLY])
    with pytest.raises(ValueError, match="Prover needs"):
        ProverAgent(provider).propose(_task(**{missing: None}))
    assert provider.requests == []


def test_requirements_and_signature_are_not_shown():
    task = _task(requirements="Count the zero entries of the array.", signature="method Other()")
    _, messages = _messages(task)
    text = "\n".join(message.content for message in messages)
    assert "Count the zero entries" not in text and "method Other()" not in text


def test_toy_example_is_annotation_only():
    assert EXAMPLE_BEFORE != EXAMPLE_AFTER
    assert check_integrity(EXAMPLE_BEFORE).ok and check_integrity(EXAMPLE_AFTER).ok
    assert executable_fingerprint(EXAMPLE_BEFORE) == executable_fingerprint(EXAMPLE_AFTER)
    assert "SumOfOdds" in ProverAgent(FakeProvider([])).system_prompt()
    assert "SumOfOdds" not in ProverResponse.EXAMPLE  # a second toy, not the json example again


def _view(category, line=3):
    return DiagnosticView(line=line, column=0, category=category, message="m", source_line="x")


def test_hint_helper_maps_categories_in_first_seen_order_without_duplicates():
    views = (_view("termination"), _view("bounds"), _view("termination"), _view("syntax"),
             _view("invariant_maintenance"), _view("unknown"))
    assert suggest_from_diagnostics(views) == (
        DIAGNOSTIC_HINTS["termination"], DIAGNOSTIC_HINTS["bounds"],
        DIAGNOSTIC_HINTS["invariant_maintenance"])
    assert suggest_from_diagnostics(()) == ()
    assert suggest_from_diagnostics([_view("resolution"), _view("verification")]) == ()


def test_hint_helper_texts_match_the_plan():
    assert "0 <= i <= a.Length" in DIAGNOSTIC_HINTS["bounds"]
    assert "decreases" in DIAGNOSTIC_HINTS["termination"]
    assert "too strong" in DIAGNOSTIC_HINTS["invariant_maintenance"]
    assert "missing" in DIAGNOSTIC_HINTS["invariant_maintenance"]
    assert "already scanned" in DIAGNOSTIC_HINTS["postcondition"]
    for hint in DIAGNOSTIC_HINTS.values():
        for fragment in LEAK_FRAGMENTS:
            assert fragment not in hint


def test_hint_helper_ignores_message_text():
    misleading = DiagnosticView(3, 0, "syntax", "decreases clause might not decrease", None)
    assert suggest_from_diagnostics((misleading,)) == ()


def test_hints_are_off_by_default_and_shown_when_enabled():
    _, plain = _messages()
    assert "\nHints\n" not in plain[1].content
    for hint in DIAGNOSTIC_HINTS.values():
        assert hint not in plain[1].content

    result, hinted = _messages(diagnostic_hints=True)
    user = hinted[1].content
    expected = (f"Hints\n- {DIAGNOSTIC_HINTS['postcondition']}\n- {DIAGNOSTIC_HINTS['bounds']}\n")
    assert expected in user
    assert user.index("Dafny diagnostics") < user.index("\nHints\n") < user.index("Earlier attempts")
    assert hinted[0].content == plain[0].content
    assert result.prompt_version == f"prover-1-hints+{PROMPTING_VERSION}"


def test_enabled_hints_without_known_categories_add_no_section():
    _, messages = _messages(_task(diagnostics=(_view("verification"),)), diagnostic_hints=True)
    assert "\nHints\n" not in messages[1].content
