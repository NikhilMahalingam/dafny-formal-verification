"""Corrector agent (06.4) with FakeProvider: no key, no network, no Dafny."""

import json
import re
from pathlib import Path

import pytest

from dafny_agents.agents.base import AgentStatus
from dafny_agents.agents.corrector import CorrectorAgent
from dafny_agents.agents.messages import AgentInput, AttemptSummary, DiagnosticView, FuzzFailureView
from dafny_agents.agents.prompting import CONTRACT_TITLE, FUZZ_FAILURES_LIMIT, PROMPTING_VERSION
from dafny_agents.agents.schemas import CorrectorResponse, Diagnosis
from dafny_agents.llm.testing import FakeProvider
from dafny_agents.oracles import ORACLE_RULES
from dafny_agents.safeguards.specification import FrozenSpecification

ROOT = Path(__file__).resolve().parents[2]
BENCHMARKS = ROOT / "benchmarks"
BENCHMARK_IDS = sorted(path.name for path in BENCHMARKS.iterdir() if path.is_dir())
FRAGMENTS = ("benchmarks/", "benchmarks\\", "evaluation/", "evaluation\\", "requirements.md",
             "verified.dfy", "buggy.dfy", "incomplete.dfy", "buggy_benchmarks", "manifest",
             "classification", "incomplete_proof", "buggy", "reference")
DFY_NAME = re.compile(r"[\w.-]+\.dfy")

# Hand-built copies of freeze_specification(<buggy.dfy>), so these tests never run Dafny.
CONTRACTS = {
    "max_integer": FrozenSpecification(
        "MaxInteger", "method MaxInteger(first: int, second: int) returns (larger: int)",
        (("ensures", "ensures larger >= first"), ("ensures", "ensures larger >= second"),
         ("ensures", "ensures larger == first || larger == second")), (), "0" * 64),
    "array_max": FrozenSpecification(
        "ArrayMax", "method ArrayMax(values: array<int>) returns (maximum: int)",
        (("requires", "requires values.Length > 0"),
         ("ensures", "ensures exists index :: 0 <= index < values.Length && values[index] == maximum"),
         ("ensures", "ensures forall index :: 0 <= index < values.Length ==> values[index] <= maximum")),
        (), "1" * 64),
    "linear_search": FrozenSpecification(
        "LinearSearch", "method LinearSearch(values: array<int>, target: int) returns (index: int)",
        (("ensures", "ensures index != -1 ==> 0 <= index < values.Length && values[index] == target"),
         ("ensures", "ensures index == -1 ==> forall position ::\n"
                     "    0 <= position < values.Length ==> values[position] != target")),
        (), "2" * 64),
}
# One concrete counterexample per buggy benchmark, as the fuzzer would report it.
COUNTEREXAMPLES = {
    "max_integer": ((1, 2), 1),
    "array_max": (([1, 5],), 1),
    "linear_search": (([1, 2], 2), -1),
}
PROGRAM = "method M() returns (r: int)\n  ensures r == 1\n{\n  r := 1;\n}\n"
CONTRACT = FrozenSpecification("M", "method M() returns (r: int)", (("ensures", "ensures r == 1"),), (),
                               "3" * 64)
TASK = AgentInput(requirements=None, signature=None, candidate_source="method M() returns (r: int)\n"
                  "  ensures r == 1\n{\n  r := 0;\n}\n", frozen_contract=CONTRACT)


def _reply(diagnosis, program=PROGRAM, explanation="Assigned the wrong value."):
    data = {"diagnosis": diagnosis, "explanation": explanation}
    if program is not ...:
        data["program"] = program
    return json.dumps(data)


def _user(messages):
    assert [message.role for message in messages] == ["system", "user"]
    return messages[1].content


def _failure(arguments, observed=0, rule="any value"):
    return FuzzFailureView(arguments, observed, "wrong_result", rule)


def test_agent_identity():
    agent = CorrectorAgent(FakeProvider([]))
    assert agent.name == "corrector"
    assert agent.PROMPT_VERSION == "corrector-1"
    assert agent.response_model is CorrectorResponse
    assert agent.prompt_version == f"corrector-1+{PROMPTING_VERSION}"
    assert agent.max_fuzz_failures == FUZZ_FAILURES_LIMIT == 3


@pytest.mark.parametrize("diagnosis", [
    Diagnosis.IMPLEMENTATION_BUG, Diagnosis.MISSING_PROOF_ANNOTATION, Diagnosis.BOTH,
])
def test_repair_diagnoses_parse_with_a_program(diagnosis):
    provider = FakeProvider([_reply(diagnosis.value, f"```dafny\n{PROGRAM}```")])
    result = CorrectorAgent(provider).propose(TASK, request_id="repair-1")

    assert len(provider.requests) == 1 and provider.requests[0].json_mode
    assert provider.requests[0].request_id == "repair-1"
    assert result.status is AgentStatus.PROPOSED and result.agent == "corrector"
    assert result.response.diagnosis is diagnosis  # captured for 06.5 scoring
    assert result.response.program == PROGRAM  # fence stripped


@pytest.mark.parametrize("program", [None, ...])
def test_contract_suspect_may_omit_the_program(program):
    result = CorrectorAgent(FakeProvider([_reply("contract_suspect", program)])).propose(TASK)
    assert result.status is AgentStatus.PROPOSED
    assert result.response.diagnosis is Diagnosis.CONTRACT_SUSPECT
    assert result.response.program is None


def test_contract_suspect_may_still_carry_a_program():
    result = CorrectorAgent(FakeProvider([_reply("contract_suspect")])).propose(TASK)
    assert result.status is AgentStatus.PROPOSED and result.response.program == PROGRAM


@pytest.mark.parametrize("diagnosis", ["implementation_bug", "missing_proof_annotation", "both"])
@pytest.mark.parametrize("program", [None, ...])
def test_program_is_required_for_every_other_diagnosis(diagnosis, program):
    result = CorrectorAgent(FakeProvider([_reply(diagnosis, program)])).propose(TASK)
    assert result.status is AgentStatus.MALFORMED and result.response is None
    assert "program is required unless diagnosis is contract_suspect" in result.error


@pytest.mark.parametrize("content", [
    _reply("incomplete_proof"),  # a manifest classification is not a diagnosis
    json.dumps({"diagnosis": "both", "explanation": "x", "program": PROGRAM, "extra": 1}),
    _reply("both", "   "),
])
def test_invalid_replies_are_malformed(content):
    result = CorrectorAgent(FakeProvider([content])).propose(TASK)
    assert result.status is AgentStatus.MALFORMED and result.error


@pytest.mark.parametrize("missing", ["candidate_source", "frozen_contract"])
def test_missing_candidate_or_contract_fails_before_any_call(missing):
    provider = FakeProvider([_reply("both")])
    task = AgentInput(**{**TASK.__dict__, missing: None})
    with pytest.raises(ValueError, match=missing):
        CorrectorAgent(provider).propose(task)
    assert provider.requests == []


@pytest.mark.parametrize("limit", [0, -1, True, 2.0])
def test_fuzz_limit_must_be_a_positive_integer(limit):
    with pytest.raises(ValueError):
        CorrectorAgent(FakeProvider([]), max_fuzz_failures=limit)


def test_prompt_sections_in_order():
    task = AgentInput(
        requirements="Return one.", signature=None, candidate_source=TASK.candidate_source,
        frozen_contract=CONTRACT,
        diagnostics=(DiagnosticView(5, 2, "Verifier", "a postcondition could not be proved",
                                    "  r := 0;"),),
        fuzz_failures=(_failure((), 0, "the value 1"),),
        history=(AttemptSummary("method M() {}", "Dafny reported name or type errors."),),
    )
    messages = CorrectorAgent(FakeProvider([])).build_messages(task)
    system, user = messages[0].content, _user(messages)

    assert "single standalone method" in system  # the shared preamble
    assert "authoritative" in system and "null" in system
    titles = ["Task\n", "authoritative; do not change it", CONTRACT_TITLE, "Requirements\nReturn one.",
              "Candidate\ncandidate.dfy\n```dafny", "Dafny diagnostics\n1. candidate.dfy line 5, column 3",
              "Failing test cases\n", "How to decide\n", "Reply format\n", "Earlier attempts\n"]
    positions = [user.index(title) for title in titles]
    assert positions == sorted(positions)
    assert "```dafny\nmethod M() returns (r: int)\n  ensures r == 1\n```" in user  # contract, no body
    assert "Prefer the smallest edit" in user
    for value in Diagnosis:
        assert value.value in user
    assert CorrectorResponse.EXAMPLE.strip() in user
    assert "Your proposal 1\n```dafny\nmethod M() {}\n```" in user


def test_optional_sections_are_left_out():
    user = _user(CorrectorAgent(FakeProvider([])).build_messages(TASK))
    assert "Requirements" not in user
    assert "Failing test cases" not in user
    assert "Earlier attempts" not in user
    assert "Dafny diagnostics\n(none)" in user
    assert CONTRACT_TITLE in user and "How to decide" in user


def test_fuzz_failures_show_exact_arguments_and_the_rule():
    failures = (
        FuzzFailureView(([3, -7, 3], 0), -1, "wrong_result", ORACLE_RULES["linear_search"]),
        FuzzFailureView((-2, "a\nb"), None, "runtime_error", "the value 1"),
    )
    task = AgentInput(**{**TASK.__dict__, "fuzz_failures": failures})
    user = _user(CorrectorAgent(FakeProvider([])).build_messages(task))
    assert "1. arguments: ([3, -7, 3], 0)\n   observed: -1 (wrong_result)\n" in user
    assert f"   expected: {ORACLE_RULES['linear_search']}" in user
    assert "2. arguments: (-2, 'a\\nb')\n   observed: no value (runtime_error)" in user


@pytest.mark.parametrize("limit, shown", [(None, 3), (1, 1), (5, 5)])
def test_fuzz_failures_are_bounded_to_the_first_n(limit, shown):
    failures = tuple(_failure((number,)) for number in range(1, 7))
    task = AgentInput(**{**TASK.__dict__, "fuzz_failures": failures})
    agent = CorrectorAgent(FakeProvider([])) if limit is None else CorrectorAgent(
        FakeProvider([]), max_fuzz_failures=limit)
    user = _user(agent.build_messages(task))
    for number in range(1, 7):
        assert (f"arguments: ({number},)" in user) is (number <= shown)
    assert f"({6 - shown} more failing cases not shown)" in user


def test_oracle_rules_cover_every_benchmark():
    manifest = json.loads((ROOT / "evaluation" / "benchmark_manifest.json").read_text(encoding="utf-8"))
    manifest_ids = sorted(entry["id"] for entry in manifest["benchmarks"])
    assert sorted(ORACLE_RULES) == BENCHMARK_IDS == manifest_ids
    for rule in ORACLE_RULES.values():
        assert isinstance(rule, str) and rule.strip()
        for benchmark_id in BENCHMARK_IDS:
            assert benchmark_id not in rule
        for fragment in FRAGMENTS:
            assert fragment not in rule
    with pytest.raises(TypeError):
        ORACLE_RULES["max_integer"] = "anything"  # type: ignore[index]


@pytest.mark.parametrize("benchmark", BENCHMARK_IDS)
def test_prompt_has_no_leak_words(benchmark):
    folder = BENCHMARKS / benchmark
    source = (folder / "buggy.dfy").read_text(encoding="utf-8")
    arguments, observed = COUNTEREXAMPLES[benchmark]
    task = AgentInput(
        requirements=(folder / "requirements.md").read_text(encoding="utf-8"),
        signature=None,
        candidate_source=source,
        frozen_contract=CONTRACTS[benchmark],
        diagnostics=(DiagnosticView(3, 1, "Verifier", "a postcondition could not be proved", None),),
        fuzz_failures=(FuzzFailureView(arguments, observed, "wrong_result", ORACLE_RULES[benchmark]),),
        history=(AttemptSummary(source, f"see benchmarks/{benchmark}/buggy.dfy"),),
    )
    messages = CorrectorAgent(FakeProvider([])).build_messages(task)
    prompt = "\n".join(message.content for message in messages)

    for fragment in FRAGMENTS:
        assert fragment not in prompt, fragment
    for benchmark_id in BENCHMARK_IDS:
        assert benchmark_id not in prompt, benchmark_id
    assert set(DFY_NAME.findall(prompt)) == {"candidate.dfy"}
    assert ORACLE_RULES[benchmark] in prompt


def test_build_messages_is_deterministic():
    agent = CorrectorAgent(FakeProvider([]))
    assert agent.build_messages(TASK) == agent.build_messages(TASK)
