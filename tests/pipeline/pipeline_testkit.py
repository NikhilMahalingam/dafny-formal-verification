"""Shared stubs for the pipeline unit tests: no Dafny, no fuzzer, no network, no key.

Not a test module. ``no_dafny`` is an autouse fixture: import it into each test file so an
unstubbed Dafny path fails loudly instead of quietly turning into a pipeline status.
"""

import json
from datetime import UTC, datetime, timedelta

import pytest

from dafny_agents import _dafny_process
from dafny_agents.agents.candidate import CandidateEvaluation, CandidateVerdict, VacuityCheck, VacuityStatus
from dafny_agents.agents.translator import TranslationCheck
from dafny_agents.fuzzing.executor import ExecutionResult, ExecutionStatus
from dafny_agents.fuzzing.fuzzer import FailureCategory, FuzzFailure, FuzzingResult, FuzzingStatus
from dafny_agents.llm.types import ChatResponse, TokenUsage
from dafny_agents.pipeline import PipelineConfig, PipelineTools
from dafny_agents.pipeline.records import text_sha256
from dafny_agents.safeguards.integrity import IntegrityCheck
from dafny_agents.safeguards.specification import FrozenSpecification
from dafny_agents.verification.dafny_runner import VerificationResult
from dafny_agents.verification.diagnostics import Diagnostic, VerificationOutcome, VerificationStatus

SIGNATURE = "method Copy(x: int) returns (r: int)"
CONTRACT = FrozenSpecification("Copy", SIGNATURE, (("ensures", "ensures r == x"),), (), "a" * 64)
OTHER_CONTRACT = FrozenSpecification("Copy", SIGNATURE, (("ensures", "ensures r >= x"),), (), "b" * 64)


def program(body: str, ensures: str = "ensures r == x") -> str:
    """A one-method program; line 3 is the method's opening brace."""
    return f"{SIGNATURE}\n  {ensures}\n{{\n  {body}\n}}\n"


BUGGY = program("r := 0;")
FIXED = program("r := x;")
PROVED = program("r := x; assert r == x;")
WEAKENED = program("r := 0;", ensures="ensures true")

_DAFNY_STATUS = {
    CandidateVerdict.VERIFIED: VerificationStatus.VERIFIED,
    CandidateVerdict.VERIFICATION_FAILED: VerificationStatus.VERIFICATION_FAILED,
    CandidateVerdict.SYNTAX_ERROR: VerificationStatus.SYNTAX_ERROR,
    CandidateVerdict.RESOLUTION_ERROR: VerificationStatus.RESOLUTION_ERROR,
    CandidateVerdict.TIMEOUT: VerificationStatus.TIMEOUT,
}


def postcondition_failure(line: int = 3) -> Diagnostic:
    return Diagnostic("a postcondition could not be proved on this return path", "postcondition", None,
                      "candidate.dfy", line, 0)


def evaluation(verdict: CandidateVerdict, source: str, *, feedback: str | None = None,
               diagnostics: tuple[Diagnostic, ...] | None = None) -> CandidateEvaluation:
    status = _DAFNY_STATUS.get(verdict)
    outcome = None
    if status is not None:
        if diagnostics is None:
            failed = verdict is CandidateVerdict.VERIFICATION_FAILED
            diagnostics = (postcondition_failure(),) if failed else ()
        outcome = VerificationOutcome(status, VerificationResult(0, 0.0), diagnostics, None, None)
    return CandidateEvaluation(verdict, text_sha256(source), None, IntegrityCheck(True, ()), outcome,
                               feedback or f"feedback: {verdict.value}", "Copy")


def execution(value: int | None) -> ExecutionResult:
    return ExecutionResult(0, 0.0, status=ExecutionStatus.EXECUTED, returned_value=value)


def failure(category: FailureCategory, arguments: object = (3,), actual: int | None = 0,
            index: int = 0) -> FuzzFailure:
    return FuzzFailure(case_index=index, arguments=arguments, category=category, expected=99,
                       execution=None if actual is None else execution(actual),
                       error="SECRET-ERROR" if category is FailureCategory.ORACLE_ERROR else None)


def fuzz_result(status: FuzzingStatus, *, planned: int = 3, attempted: int | None = None,
                passed: int | None = None, failures: tuple[FuzzFailure, ...] = ()) -> FuzzingResult:
    attempted = planned if attempted is None else attempted
    passed = (planned - len(failures)) if passed is None else passed
    return FuzzingResult(benchmark_id="copy", status=status, elapsed_seconds=0.0, planned_tests=planned,
                         attempted_tests=attempted, passed_tests=passed, failures=failures)


PASSED = fuzz_result(FuzzingStatus.PASSED)
WRONG = fuzz_result(FuzzingStatus.INCORRECT_OUTPUT, failures=(
    failure(FailureCategory.INCORRECT_OUTPUT, (3,), 0),))


class FakeClock:
    def __init__(self, step: float = 0.0) -> None:
        self.now = 0.0
        self.step = step

    def __call__(self) -> float:
        self.now += self.step
        return self.now


class Stubs:
    """Scripted Dafny, freezing, vacuity and fuzzing, keyed by the exact source text."""

    def __init__(self, verdicts: dict[str, object] | None = None, *, fuzz: dict[str,
                                                                                FuzzingResult] | None = None,
                 contract: FrozenSpecification = CONTRACT, vacuity: VacuityStatus = VacuityStatus.NOT_VACUOUS,
                 translation: dict[str, TranslationCheck] | None = None, clock: FakeClock | None = None,
                 fuzz_allowed: bool = True) -> None:
        self.verdicts = dict(verdicts or {})
        self.fuzz = dict(fuzz or {})
        self.contract = contract
        self.vacuity = vacuity
        self.translation = dict(translation or {})
        self.clock = clock or FakeClock()
        self.fuzz_allowed = fuzz_allowed
        self.evaluations: list[tuple[str, FrozenSpecification | None, str | None]] = []
        self.fuzzed: list[str] = []
        self.sleeps: list[float] = []

    def evaluate(self, source, *, frozen_contract, preserve_executable_of=None, timeout=60):
        self.evaluations.append((source, frozen_contract, preserve_executable_of))
        if frozen_contract is None and ("nocontract", source) in self.verdicts:
            item = self.verdicts[("nocontract", source)]
        else:
            item = self.verdicts.get(source, CandidateVerdict.VERIFICATION_FAILED)
        if isinstance(item, CandidateEvaluation):
            return item
        return evaluation(item, source)

    def freeze(self, source):
        return self.contract

    def vacuity_check(self, frozen, source, timeout=60):
        return VacuityCheck(self.vacuity, f"probe: {self.vacuity.value}", None)

    def check_translation(self, source, signature):
        if source in self.translation:
            return self.translation[source]
        return TranslationCheck((), IntegrityCheck(True, ()), self.contract)

    def fuzz_program(self, path, benchmark_id, *, random_count=100, seed=42, **_):
        if not self.fuzz_allowed:
            raise AssertionError("the fuzzer must not be called")
        source = path.read_text(encoding="utf-8")
        self.fuzzed.append(source)
        return self.fuzz.get(source, PASSED)

    def tools(self) -> PipelineTools:
        start = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)
        return PipelineTools(
            evaluate_candidate=self.evaluate, check_translation=self.check_translation,
            freeze_specification=self.freeze, check_contract_vacuity=self.vacuity_check,
            fuzz_program=self.fuzz_program, git_commit=lambda: "c" * 40, dafny_version=lambda: "4.11.0",
            clock=self.clock, now=lambda: start + timedelta(seconds=self.clock.now), sleep=self.sleeps.append,
        )


def prover_reply(source: str, notes: str = "Added an assertion.") -> str:
    return json.dumps({"program": source, "notes": notes})


def corrector_reply(source: str | None, diagnosis: str = "implementation_bug") -> str:
    data = {"diagnosis": diagnosis, "explanation": "Fixed the assignment."}
    if source is not None:
        data["program"] = source
    return json.dumps(data)


def translator_reply(source: str) -> str:
    return json.dumps({"program": source, "assumptions": []})


def with_usage(content: str, input_tokens: int = 100, output_tokens: int = 50) -> ChatResponse:
    return ChatResponse(content=content, reasoning_content=None, finish_reason="stop",
                        usage=TokenUsage(input_tokens, output_tokens), model="fake-model", response_id="r",
                        latency_seconds=0.0)


def config(tmp_path, **changes) -> PipelineConfig:
    changes.setdefault("output_root", tmp_path / "runs")
    return PipelineConfig(**changes)


@pytest.fixture(autouse=True)
def no_dafny(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("a unit test tried to start a subprocess (Dafny or the fuzzer)")
    monkeypatch.setattr(_dafny_process, "run_process", refuse)
