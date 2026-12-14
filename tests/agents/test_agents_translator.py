"""Translator agent (06.2): prompt content, reply parsing and the shape check, with Dafny stubbed."""

import json
import re
from pathlib import Path

import pytest

from dafny_agents.agents import translator
from dafny_agents.agents.base import AgentStatus
from dafny_agents.agents.messages import AgentInput, AttemptSummary
from dafny_agents.agents.prompting import PROMPTING_VERSION, SYSTEM_PREAMBLE
from dafny_agents.agents.schemas import TranslatorResponse
from dafny_agents.agents.translator import (
    EXAMPLE_PROGRAM,
    LAYOUT_FEEDBACK,
    NO_METHOD_FEEDBACK,
    UNBALANCED_FEEDBACK,
    TranslatorAgent,
    check_translation,
    check_translation_shape,
)
from dafny_agents.llm.testing import FakeProvider
from dafny_agents.safeguards.specification import FrozenSpecification, SpecificationError

BENCHMARKS = Path(__file__).resolve().parents[2] / "benchmarks"
BENCHMARK_IDS = sorted(path.parent.name for path in BENCHMARKS.glob("*/signature.dfy"))
LEAK_FRAGMENTS = ("benchmarks/", "benchmarks\\", "evaluation/", "evaluation\\", "requirements.md",
                  "verified.dfy", "buggy.dfy", "incomplete.dfy", "buggy_benchmarks", "signature.dfy",
                  "manifest", "reference")
DFY_NAME = re.compile(r"[\w.-]+\.dfy")

SIGNATURE = "method MaxInteger(first: int, second: int) returns (larger: int)"
PROGRAM = """\
method MaxInteger(first: int, second: int) returns (larger: int)
  ensures larger >= first && larger >= second
  ensures larger == first || larger == second
{
  if first >= second {
    larger := first;
  } else {
    larger := second;
  }
}
"""
FROZEN = FrozenSpecification("MaxInteger", SIGNATURE, (), (), "0" * 64)


def _task(**changes):
    fields = dict(requirements="Return the larger of two integers.", signature=SIGNATURE,
                  candidate_source=None, frozen_contract=None)
    fields.update(changes)
    return AgentInput(**fields)


def _user_prompt(task):
    messages = TranslatorAgent(FakeProvider([])).build_messages(task)
    assert [message.role for message in messages] == ["system", "user"]
    assert messages[0].content == SYSTEM_PREAMBLE
    return messages[1].content


@pytest.fixture
def freeze_calls(monkeypatch):
    calls = []

    def fake_freeze(source):
        calls.append(source)
        return FROZEN

    monkeypatch.setattr(translator, "freeze_specification", fake_freeze)
    return calls


# Prompt ------------------------------------------------------------------------------------------


def test_signature_files_were_found():
    assert BENCHMARK_IDS == ["array_max", "linear_search", "max_integer"]


@pytest.mark.parametrize("benchmark", BENCHMARK_IDS)
def test_signature_file_is_the_reference_header_line_only(benchmark):
    signature = (BENCHMARKS / benchmark / "signature.dfy").read_text(encoding="utf-8")
    verified = (BENCHMARKS / benchmark / "verified.dfy").read_text(encoding="utf-8")
    assert signature.splitlines() == [verified.splitlines()[0]]
    assert signature.endswith("\n")
    for word in ("requires", "ensures", "{", "}"):
        assert word not in signature


@pytest.mark.parametrize("benchmark", BENCHMARK_IDS)
def test_prompt_has_requirements_and_signature_and_no_leaks(benchmark):
    folder = BENCHMARKS / benchmark
    requirements = (folder / "requirements.md").read_text(encoding="utf-8")
    signature = (folder / "signature.dfy").read_text(encoding="utf-8")
    prompt = _user_prompt(_task(requirements=requirements, signature=signature))

    assert requirements.strip() in prompt
    assert f"```dafny\n{signature.strip()}\n```" in prompt
    for fragment in LEAK_FRAGMENTS:
        assert fragment not in prompt, fragment
    for benchmark_id in BENCHMARK_IDS:
        assert benchmark_id not in prompt, benchmark_id
    assert DFY_NAME.findall(prompt) == []


def test_prompt_states_the_rules_example_and_reply_format():
    prompt = _user_prompt(_task())
    for text in ("nothing weaker", "invariant", "decreases", "assume", "Do not add other methods",
                 "method Add(x: int, y: int) returns (sum: int)", "Reply with one json object",
                 '"assumptions"'):
        assert text in prompt, text
    assert TranslatorResponse.EXAMPLE.strip() in prompt
    assert "Earlier attempts" not in prompt


def test_prompt_renders_history():
    history = (AttemptSummary("method MaxInteger() {}", "The method header differs."),)
    prompt = _user_prompt(_task(history=history))
    assert "Earlier attempts" in prompt and "Your proposal 1" in prompt
    assert "The method header differs." in prompt


@pytest.mark.parametrize("change", [{"requirements": None}, {"requirements": "  "}, {"signature": None},
                                    {"signature": ""}])
def test_missing_requirements_or_signature_is_a_caller_error(change):
    with pytest.raises(ValueError):
        TranslatorAgent(FakeProvider([])).build_messages(_task(**change))


def test_worked_example_follows_its_own_rules(freeze_calls):
    from dafny_agents.safeguards.integrity import check_integrity

    assert check_integrity(EXAMPLE_PROGRAM).ok
    assert check_integrity(json.loads(TranslatorResponse.EXAMPLE)["program"]).ok
    assert check_translation_shape(EXAMPLE_PROGRAM, "method Add(x: int, y: int) returns (sum: int)") == []


# Replies -----------------------------------------------------------------------------------------


def test_valid_reply_is_proposed():
    reply = json.dumps({"program": f"```dafny\n{PROGRAM}```", "assumptions": ["Ties return first."]})
    provider = FakeProvider([reply])
    result = TranslatorAgent(provider).propose(_task(), request_id="translate-1")

    assert len(provider.requests) == 1 and provider.requests[0].json_mode
    assert result.status is AgentStatus.PROPOSED and result.error is None
    assert result.agent == "translator"
    assert result.prompt_version == f"translator-1+{PROMPTING_VERSION}"
    assert result.response == TranslatorResponse(program=PROGRAM, assumptions=["Ties return first."])


@pytest.mark.parametrize("reply", [
    "not json",
    json.dumps({"program": PROGRAM}),
    json.dumps({"program": PROGRAM, "assumptions": [], "notes": "extra"}),
    json.dumps({"program": "   ", "assumptions": []}),
])
def test_unusable_reply_is_malformed_with_feedback(reply):
    result = TranslatorAgent(FakeProvider([reply])).propose(_task())
    assert result.status is AgentStatus.MALFORMED and result.response is None
    assert result.error is not None
    assert "json" in result.error.lower() or "program" in result.error


# Shape check -------------------------------------------------------------------------------------


def test_correct_program_passes_and_is_frozen_once(freeze_calls):
    assert check_translation_shape(PROGRAM, SIGNATURE) == []
    assert freeze_calls == [PROGRAM]


def test_spacing_and_comments_in_the_header_are_ignored(freeze_calls):
    program = PROGRAM.replace("(first: int, second: int)", "( first:int, // a\n second : int )")
    assert check_translation_shape(program, SIGNATURE + "\n") == []


def test_helper_function_is_allowed_by_the_textual_check(freeze_calls):
    program = "function Larger(a: int, b: int): int\n{\n  if a >= b then a else b\n}\n\n" + PROGRAM
    assert check_translation_shape(program, SIGNATURE) == []


@pytest.mark.parametrize("program", [
    PROGRAM.replace("method MaxInteger", "method Max"),
    PROGRAM.replace("second: int)", "second: nat)"),
    PROGRAM.replace("returns (larger: int)", "returns (result: int)"),
    "ghost " + PROGRAM,
])
def test_changed_signature_fails_without_freezing(program, freeze_calls):
    problems = check_translation_shape(program, SIGNATURE)
    assert len(problems) == 1 and problems[0].startswith("The method header differs")
    assert SIGNATURE in problems[0]
    assert freeze_calls == []


def test_two_methods_fail(freeze_calls):
    program = PROGRAM + "\nmethod Helper(x: int) returns (y: int)\n{\n  y := x;\n}\n"
    problems = check_translation_shape(program, SIGNATURE)
    assert problems == [translator._many_methods_feedback(2)]
    assert freeze_calls == []


def test_two_methods_with_wrong_names_report_both_problems(freeze_calls):
    program = PROGRAM.replace("MaxInteger", "A") + PROGRAM.replace("MaxInteger", "B")
    problems = check_translation_shape(program, SIGNATURE)
    assert len(problems) == 2 and "2 methods" in problems[0]


def test_class_wrapper_fails(freeze_calls):
    program = "class Wrapper {\n" + PROGRAM + "}\n"
    assert check_translation_shape(program, SIGNATURE) == [NO_METHOD_FEEDBACK]
    assert freeze_calls == []


def test_unbalanced_program_fails(freeze_calls):
    assert check_translation_shape(PROGRAM + "}", SIGNATURE) == [UNBALANCED_FEEDBACK]
    assert check_translation_shape(PROGRAM + "/* open", SIGNATURE) == [UNBALANCED_FEEDBACK]


def test_layout_error_is_sanitized_and_kept_for_the_record(monkeypatch):
    raw = "Dafny could not resolve the source: /tmp/dafny-specification-x/source.dfy(3,4): Error"

    def failing_freeze(source):
        raise SpecificationError(raw)

    monkeypatch.setattr(translator, "freeze_specification", failing_freeze)
    assert check_translation_shape(PROGRAM, SIGNATURE) == [LAYOUT_FEEDBACK]
    check = check_translation(PROGRAM, SIGNATURE)
    assert not check.ok and check.frozen is None
    assert check.problems == (LAYOUT_FEEDBACK,) and check.specification_error == raw
    assert "/tmp" not in check.feedback and "source.dfy" not in check.feedback


def test_check_translation_keeps_the_frozen_contract(freeze_calls):
    check = check_translation(PROGRAM, SIGNATURE)
    assert check.ok and check.frozen is FROZEN and check.integrity.ok
    assert check.problems == () and check.feedback == ""
    assert freeze_calls == [PROGRAM]


def test_integrity_runs_first_and_stops_before_the_signature_and_freeze(freeze_calls):
    program = PROGRAM.replace("method MaxInteger", "method Other").replace(
        "  if first", "  assume first > 0;\n  if first")
    check = check_translation(program, SIGNATURE)
    assert not check.ok and check.frozen is None
    assert len(check.problems) == 1 and "assume statement" in check.problems[0]
    assert freeze_calls == []


def test_signature_problem_stops_check_translation_before_freeze(freeze_calls):
    check = check_translation(PROGRAM.replace("MaxInteger", "Max"), SIGNATURE)
    assert not check.ok and check.integrity.ok and check.problems[0].startswith("The method header")
    assert freeze_calls == []
