"""The pipeline state machine (06.5): Translator, Prover, Corrector, Dafny, safeguards and fuzzing.

Every Dafny-, fuzzer- and clock-dependent function the loop uses comes from ``PipelineTools``, so
tests replace them without Dafny. The provider is wrapped once in ``RecordingProvider`` (writing
``calls.jsonl`` in the run directory) and once in a counter that sees every outbound request.
"""

import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from tempfile import TemporaryDirectory

from ..agents.base import AgentResult, AgentStatus, BaseAgent
from ..agents.candidate import (
    CandidateEvaluation,
    CandidateVerdict,
    VacuityCheck,
    check_contract_vacuity,
    evaluate_candidate,
)
from ..agents.corrector import CorrectorAgent
from ..agents.messages import CANDIDATE_NAME, AgentInput, AttemptSummary, FuzzFailureView, diagnostics_view
from ..agents.prover import ProverAgent
from ..agents.schemas import Diagnosis
from ..agents.translator import TranslationCheck, TranslatorAgent, check_translation
from ..fuzzing.fuzzer import FailureCategory, FuzzingResult, FuzzingStatus, fuzz_program, supports_fuzzing
from ..llm.transcript import RecordingProvider, settings_dict
from ..llm.types import ChatRequest, ChatResponse, LLMProvider, TokenUsage
from ..oracles import ORACLE_RULES
from ..safeguards.specification import FrozenSpecification, SpecificationError, freeze_specification
from . import records
from .budget import Budget, BudgetTracker, Limit
from .records import CallAttempt, RunRecorder, StepRecord, text_sha256
from .review import ContractApproval, ReviewOutcome, ReviewState, Reviewer, review_contract


class PipelineStatus(StrEnum):
    VERIFIED_AND_TESTED = "VERIFIED_AND_TESTED"
    VERIFIED_UNTESTED = "VERIFIED_UNTESTED"
    VERIFIED_UNREVIEWED_CONTRACT = "VERIFIED_UNREVIEWED_CONTRACT"
    VERIFIED_BUT_WRONG = "VERIFIED_BUT_WRONG"
    NEEDS_CONTRACT_REVIEW = "NEEDS_CONTRACT_REVIEW"
    BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"
    PROVIDER_FAILURE = "PROVIDER_FAILURE"
    INPUT_REJECTED = "INPUT_REJECTED"
    CONTRACT_REJECTED_BY_REVIEWER = "CONTRACT_REJECTED_BY_REVIEWER"
    EVALUATION_ERROR = "EVALUATION_ERROR"


VERIFIED_STATUSES = frozenset({
    PipelineStatus.VERIFIED_AND_TESTED, PipelineStatus.VERIFIED_UNTESTED,
    PipelineStatus.VERIFIED_UNREVIEWED_CONTRACT,
})


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _new_run_id() -> str:
    return uuid.uuid4().hex[:8]


@dataclass(frozen=True)
class PipelineTools:
    """Every external dependency of a run. Tests replace the Dafny, fuzzer and clock functions."""

    evaluate_candidate: Callable[..., CandidateEvaluation] = evaluate_candidate
    check_translation: Callable[[str, str], TranslationCheck] = check_translation
    freeze_specification: Callable[[str], FrozenSpecification] = freeze_specification
    check_contract_vacuity: Callable[..., VacuityCheck] = check_contract_vacuity
    fuzz_program: Callable[..., FuzzingResult] = fuzz_program
    git_commit: Callable[[], str | None] = records.git_commit
    dafny_version: Callable[[], str | None] = records.dafny_version
    clock: Callable[[], float] = time.monotonic  # wall budget
    now: Callable[[], datetime] = _utc_now  # timestamps and the run directory name
    sleep: Callable[[float], None] = time.sleep  # provider backoff


@dataclass(frozen=True)
class PipelineConfig:
    budget: Budget = Budget()
    allow_execution: bool = False
    fuzz_random_count: int = 100
    fuzz_seed: int = 42
    approvals: tuple[ContractApproval, ...] = ()  # review state comes only from records matched by sha256
    output_root: Path = Path("build/agent-runs")
    reviewer: Reviewer | None = None  # asked when no approval matches (the CLI's TTY prompt)
    prover_hints: bool = False  # ProverAgent(diagnostic_hints=...)
    max_output_tokens: int | None = None  # per agent call; None -> the provider settings' default

    def __post_init__(self) -> None:
        if not isinstance(self.budget, Budget):
            raise TypeError("budget must be a Budget")
        if any(not isinstance(item, ContractApproval) for item in self.approvals):
            raise TypeError("approvals must be ContractApproval records")
        object.__setattr__(self, "approvals", tuple(self.approvals))
        object.__setattr__(self, "output_root", Path(self.output_root))
        if self.reviewer is not None and not callable(self.reviewer):
            raise TypeError("reviewer must be callable")
        if type(self.fuzz_random_count) is not int or self.fuzz_random_count < 0:
            raise ValueError("fuzz_random_count must be a non-negative integer")


@dataclass(frozen=True)
class PipelineResult:
    status: PipelineStatus
    final_source: str | None  # the current program when the run stopped (the best attempt)
    frozen_contract: FrozenSpecification | None
    attempts: int  # agent attempts; a backoff retry is part of its attempt
    usage: TokenUsage  # counted against the budget, estimates included
    run_dir: Path
    reason: str | None = None
    contract_reviewed: bool = False
    tested: bool = False  # the final program passed fuzzing
    model_calls: int = 0  # outbound requests, backoff retries included
    diagnosis: Diagnosis | None = None  # scored Corrector diagnosis (06.5 "Diagnosis scoring")
    wall_seconds: float = 0.0


class FuzzOutcome(StrEnum):
    PASSED = "passed"
    FAILURES = "failures"  # behavioral: routed to the Corrector
    UNAVAILABLE = "fuzz_unavailable"  # not a pass, not a behavioral failure
    HARNESS_ERROR = "harness_error"  # invalid input, adapter or oracle error: the run stops


@dataclass(frozen=True)
class FuzzVerdict:
    outcome: FuzzOutcome
    views: tuple[FuzzFailureView, ...]
    summary: dict[str, object]


_VIEW_OUTCOMES = {
    FailureCategory.INCORRECT_OUTPUT: "wrong_result",
    FailureCategory.RUNTIME_ERROR: "runtime_error",
    FailureCategory.TIMEOUT: "timeout",
}
_HARNESS_CATEGORIES = frozenset({
    FailureCategory.INVALID_INPUT, FailureCategory.ADAPTER_ERROR, FailureCategory.ORACLE_ERROR,
})
_BEHAVIORAL_STATUSES = frozenset({
    FuzzingStatus.INCORRECT_OUTPUT, FuzzingStatus.RUNTIME_ERROR, FuzzingStatus.TIMEOUT,
})
_RECORDED_FAILURES = 20


def _fuzz_summary(result: FuzzingResult, outcome: FuzzOutcome) -> dict[str, object]:
    return {
        "outcome": outcome.value,
        "status": result.status.value,
        "planned_tests": result.planned_tests,
        "attempted_tests": result.attempted_tests,
        "passed_tests": result.passed_tests,
        "incorrect_outputs": result.incorrect_outputs,
        "runtime_errors": result.runtime_errors,
        "timeouts": result.timeouts,
        "invalid_or_unevaluated_tests": result.invalid_or_unevaluated_tests,
        "unexecuted_tests": result.unexecuted_tests,
        "elapsed_seconds": result.elapsed_seconds,
        "error": result.error,
        "failures": [
            {"case_index": item.case_index, "category": item.category.value, "arguments": item.arguments,
             "actual": item.actual, "error": item.error}
            for item in result.failures[:_RECORDED_FAILURES]
        ],
    }


def classify_fuzzing(result: FuzzingResult, rule: str) -> FuzzVerdict:
    """Map a ``FuzzingResult`` to the pipeline's four outcomes.

    Harness failures win over everything; then a compilation or evaluation error is
    ``UNAVAILABLE``; then behavioral failures; and only the strict rule is a pass:
    status PASSED and ``0 < planned == attempted == passed``. Views use only
    ``.arguments``, ``.actual`` and ``.category`` plus the oracle's rule text.
    """
    if any(item.category in _HARNESS_CATEGORIES for item in result.failures):
        outcome = FuzzOutcome.HARNESS_ERROR
    elif result.status in (FuzzingStatus.COMPILATION_FAILED, FuzzingStatus.EVALUATION_ERROR):
        outcome = FuzzOutcome.UNAVAILABLE
    elif result.status in _BEHAVIORAL_STATUSES:
        outcome = FuzzOutcome.FAILURES
    elif (result.status is FuzzingStatus.PASSED and result.planned_tests > 0
          and result.planned_tests == result.attempted_tests == result.passed_tests):
        outcome = FuzzOutcome.PASSED
    else:
        outcome = FuzzOutcome.UNAVAILABLE
    views: tuple[FuzzFailureView, ...] = ()
    if outcome is FuzzOutcome.FAILURES:
        views = tuple(
            FuzzFailureView(
                arguments=tuple(item.arguments) if isinstance(item.arguments, (list, tuple))
                else (item.arguments,),
                observed=item.actual,
                outcome=_VIEW_OUTCOMES[item.category],
                expected_description=rule,
            )
            for item in result.failures if item.category in _VIEW_OUTCOMES
        )
        if not views:
            outcome = FuzzOutcome.UNAVAILABLE
    return FuzzVerdict(outcome, views, _fuzz_summary(result, outcome))


_ADOPTABLE = frozenset({CandidateVerdict.VERIFIED, CandidateVerdict.VERIFICATION_FAILED})
_INPUT_REJECTING = frozenset({
    CandidateVerdict.INTEGRITY_VIOLATION, CandidateVerdict.CONTRACT_CHANGED,
    CandidateVerdict.CONTRACT_CHECK_UNAVAILABLE, CandidateVerdict.EXECUTABLE_CHANGED,
    CandidateVerdict.SYNTAX_ERROR, CandidateVerdict.RESOLUTION_ERROR,
})
_HIDDEN_DIAGNOSTIC_VERDICTS = frozenset({CandidateVerdict.SYNTAX_ERROR, CandidateVerdict.RESOLUTION_ERROR})
DECLINED_REASON = "the reviewer declined the contract"
DECLINED_FEEDBACK = "A human reviewer declined the contract of this program. Write the contract again."


def _evaluation_dict(evaluation: CandidateEvaluation) -> dict[str, object]:
    outcome = evaluation.outcome
    return {
        "verdict": evaluation.verdict.value,
        "source_sha256": evaluation.source_sha256,
        "feedback": evaluation.feedback,
        "target_method": evaluation.target_method,
        "integrity_violations": list(evaluation.integrity.violations),
        "specification": None if evaluation.specification is None else asdict(evaluation.specification),
        "dafny_status": None if outcome is None else outcome.status.value,
        "dafny_counts": None if outcome is None else [outcome.verified_count, outcome.error_count],
    }


def _contract_dict(frozen: FrozenSpecification) -> dict[str, object]:
    return asdict(frozen)


def _postcondition_sites(evaluation: CandidateEvaluation, source: str) -> set[str]:
    """Where postconditions failed, by source-line text (line numbers shift when lines are added)."""
    if evaluation.outcome is None:
        return set()
    return {
        (view.source_line or "").strip() or f"line {view.line}"
        for view in diagnostics_view(evaluation.outcome, source) if view.category == "postcondition"
    }


class _Stop(Exception):
    def __init__(self, status: PipelineStatus, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


@dataclass
class _Draft:
    """A step being built; frozen into a ``StepRecord`` when it ends."""

    kind: str
    agent: str | None = None
    agent_status: str | None = None
    agent_error: str | None = None
    prompt_version: str | None = None
    calls: list[CallAttempt] = field(default_factory=list)
    response: dict[str, object] | None = None
    diagnosis: str | None = None
    candidate: str | None = None
    candidate_sha256: str | None = None
    verdict: str | None = None
    feedback: str | None = None
    feedback_evaluation: dict[str, object] | None = None
    adopted: bool = False
    fuzz: dict[str, object] | None = None
    detail: dict[str, object] = field(default_factory=dict)


class _CountingProvider:
    """Sees each outbound request so a call without reported usage can be estimated."""

    def __init__(self, inner: LLMProvider) -> None:
        self._inner = inner
        self.last_request: ChatRequest | None = None

    @property
    def settings(self):  # noqa: ANN201 - LLMSettings, as the protocol says
        return self._inner.settings

    def complete(self, request: ChatRequest) -> ChatResponse:
        self.last_request = request
        return self._inner.complete(request)


class PipelineRun:
    """One run of ``translate`` or ``repair``. Use ``run_translate`` / ``run_repair``."""

    def __init__(self, mode: str, provider: LLMProvider, config: PipelineConfig, tools: PipelineTools,
                 *, run_id: str | None, oracle_id: str | None, requirements: str | None,
                 signature: str | None, source: str | None) -> None:
        if config.allow_execution and (oracle_id is None or oracle_id not in ORACLE_RULES
                                       or not supports_fuzzing(oracle_id)):
            raise ValueError("allow_execution needs the oracle_id of a supported oracle")
        if oracle_id is not None and oracle_id not in ORACLE_RULES:
            raise ValueError("unknown oracle_id")
        self.mode = mode
        self.config = config
        self.tools = tools
        self.oracle_id = oracle_id
        self.requirements = requirements
        self.signature = signature
        self.source = source
        self.started_at = tools.now()
        self.run_id = run_id or _new_run_id()
        self.tracker = BudgetTracker(config.budget, tools.clock)
        self.recorder = RunRecorder(config.output_root, self.started_at, self.run_id)
        self.provider = provider
        self.counting = _CountingProvider(RecordingProvider(provider, self.recorder.calls_path))
        tokens = config.max_output_tokens
        self.translator = TranslatorAgent(self.counting, max_output_tokens=tokens)
        self.prover = ProverAgent(self.counting, max_output_tokens=tokens,
                                  diagnostic_hints=config.prover_hints)
        self.corrector = CorrectorAgent(self.counting, max_output_tokens=tokens)
        self.history: list[AttemptSummary] = []
        self.current: str | None = None
        self.current_eval: CandidateEvaluation | None = None
        self.frozen: FrozenSpecification | None = None
        self.review: ReviewOutcome | None = None
        self.fuzz_cache: dict[str, FuzzVerdict] = {}
        self.first_diagnosis: Diagnosis | None = None
        self.adopted_diagnosis: Diagnosis | None = None

    # -- plumbing ------------------------------------------------------------------------------

    @contextmanager
    def _step(self, kind: str, agent: str | None = None) -> Iterator[_Draft]:
        draft = _Draft(kind=kind, agent=agent)
        started = self.tools.clock()
        index = self.recorder.next_step_index()
        try:
            yield draft
        finally:
            values = asdict(draft)
            values["calls"] = tuple(draft.calls)
            self.recorder.append_step(StepRecord(
                index=index, elapsed_seconds=self.tools.clock() - started, **values))

    def _gate(self) -> None:
        """The soft wall-time check before a Dafny or fuzz run."""
        if self.tracker.wall_exceeded():
            raise _Stop(PipelineStatus.BUDGET_EXHAUSTED, Limit.WALL_TIME.value)

    def _max_output_tokens(self, agent: BaseAgent) -> int:
        return agent.max_output_tokens or self.counting.settings.max_output_tokens

    def _call(self, agent: BaseAgent, task: AgentInput, draft: _Draft) -> AgentResult:
        """One agent attempt: a request, plus one backoff retry after PROVIDER_UNAVAILABLE."""
        result = None
        for is_retry in (False, True):
            blocker = self.tracker.call_blocker()
            if blocker is not None:
                raise _Stop(PipelineStatus.BUDGET_EXHAUSTED, blocker.value)
            if is_retry:
                self.tools.sleep(self.config.budget.provider_retry_backoff)
                blocker = self.tracker.call_blocker()
                if blocker is not None:
                    raise _Stop(PipelineStatus.BUDGET_EXHAUSTED, blocker.value)
            else:
                self.tracker.attempts[agent.name] += 1
            self.counting.last_request = None
            request_id = f"{self.run_id}-{self.tracker.model_calls + 1:03d}"
            result = agent.propose(task, request_id=request_id)
            usage, estimated = self.tracker.record_call(
                result.call.usage, self.counting.last_request, self._max_output_tokens(agent))
            draft.calls.append(CallAttempt(
                status=result.status.value, error_type=result.call.error_type, usage=asdict(usage),
                usage_estimated=estimated, finish_reason=result.call.finish_reason,
                latency_seconds=result.call.latency_seconds, is_retry=is_retry,
            ))
            draft.agent_status = result.status.value
            draft.agent_error = result.error
            draft.prompt_version = result.prompt_version
            if result.status is not AgentStatus.PROVIDER_UNAVAILABLE:
                break
        else:
            raise _Stop(PipelineStatus.PROVIDER_FAILURE, "the provider was unavailable twice")
        if result.status is AgentStatus.PROVIDER_REJECTED:
            raise _Stop(PipelineStatus.PROVIDER_FAILURE, "the provider rejected the request")
        if result.response is not None:
            draft.response = result.response.model_dump(mode="json", exclude={"program"})
            draft.response["program_present"] = getattr(result.response, "program", None) is not None
        return result

    def _remember(self, proposal: str | None, feedback: str) -> None:
        self.history.append(AttemptSummary(proposal, feedback))

    def _store(self, draft: _Draft, program: str) -> None:
        draft.candidate = self.recorder.write_candidate(program)
        draft.candidate_sha256 = text_sha256(program)

    def _hidden_feedback(self, program: str, draft: _Draft) -> str | None:
        """Rulings 9 and 12: a Dafny run without the contract, for feedback only, never adoption."""
        self._gate()
        extra = self.tools.evaluate_candidate(program, frozen_contract=None)
        draft.feedback_evaluation = _evaluation_dict(extra)
        return extra.feedback if extra.verdict in _HIDDEN_DIAGNOSTIC_VERDICTS else None

    def _evaluate_proposal(self, program: str, draft: _Draft, *,
                           preserve: str | None) -> tuple[CandidateEvaluation, str]:
        self._gate()
        evaluation = self.tools.evaluate_candidate(
            program, frozen_contract=self.frozen, preserve_executable_of=preserve)
        draft.verdict = evaluation.verdict.value
        draft.detail["evaluation"] = _evaluation_dict(evaluation)
        feedback = evaluation.feedback
        if evaluation.verdict is CandidateVerdict.CONTRACT_CHECK_UNAVAILABLE:
            extra = self._hidden_feedback(program, draft)
            if extra:
                feedback = f"{feedback}\n{extra}"
        draft.feedback = feedback
        return evaluation, feedback

    def _review(self, frozen: FrozenSpecification, draft: _Draft) -> ReviewOutcome:
        outcome = review_contract(frozen, self.config.approvals, self.config.reviewer, now=self.tools.now)
        draft.detail["review"] = outcome.to_dict()
        if outcome.approval is not None:
            self.recorder.append_approval(outcome.approval)
        return outcome

    # -- repair mode: the input ----------------------------------------------------------------

    def _accept_input(self) -> None:
        source = self.source
        assert source is not None
        with self._step("input") as draft:
            draft.candidate_sha256 = text_sha256(source)
            self._gate()
            try:
                frozen = self.tools.freeze_specification(source)
            except SpecificationError as exc:
                draft.detail["freeze_error"] = str(exc)
                raise _Stop(PipelineStatus.INPUT_REJECTED, "the contract could not be frozen") from None
            draft.detail["contract_sha256"] = frozen.sha256
            self._gate()
            vacuity = self.tools.check_contract_vacuity(frozen, source)
            draft.detail["vacuity"] = {"status": vacuity.status.value, "reason": vacuity.reason}
            if not vacuity.ok:
                raise _Stop(PipelineStatus.INPUT_REJECTED, f"vacuity probe: {vacuity.status.value}")
            self.frozen = frozen
            self._gate()
            evaluation = self.tools.evaluate_candidate(source, frozen_contract=frozen)
            draft.verdict = evaluation.verdict.value
            draft.feedback = evaluation.feedback
            draft.detail["evaluation"] = _evaluation_dict(evaluation)
            if evaluation.verdict in _INPUT_REJECTING:
                raise _Stop(PipelineStatus.INPUT_REJECTED, f"input verdict {evaluation.verdict.value}")
            self.review = self._review(frozen, draft)
            if self.review.state is ReviewState.DECLINED:
                raise _Stop(PipelineStatus.CONTRACT_REJECTED_BY_REVIEWER, DECLINED_REASON)
            draft.adopted = True
            self.current, self.current_eval = source, evaluation

    # -- translate mode ------------------------------------------------------------------------

    def _translate(self) -> None:
        assert self.requirements is not None and self.signature is not None
        last_declined = False
        while True:
            if self.tracker.attempts_left("translator") <= 0:
                if last_declined:
                    raise _Stop(PipelineStatus.CONTRACT_REJECTED_BY_REVIEWER, DECLINED_REASON)
                raise _Stop(PipelineStatus.BUDGET_EXHAUSTED, Limit.TRANSLATOR_ATTEMPTS.value)
            last_declined = False
            with self._step("translate", "translator") as draft:
                task = AgentInput(self.requirements, self.signature, None, None, history=tuple(self.history))
                result = self._call(self.translator, task, draft)
                if result.status is not AgentStatus.PROPOSED:
                    draft.feedback = result.error or "The reply could not be used."
                    self._remember(None, draft.feedback)
                    continue
                program = result.response.program
                self._store(draft, program)
                self._gate()
                check = self.tools.check_translation(program, self.signature)
                draft.detail["translation_check"] = {
                    "problems": list(check.problems),
                    "integrity_violations": list(check.integrity.violations),
                    "specification_error": check.specification_error,
                    "contract_sha256": None if check.frozen is None else check.frozen.sha256,
                }
                if not check.ok:
                    draft.verdict = "translation_check_failed"
                    feedback = check.feedback
                    if check.specification_error is not None:
                        extra = self._hidden_feedback(program, draft)
                        if extra:
                            feedback = f"{feedback}\n{extra}"
                    draft.feedback = feedback
                    self._remember(program, feedback)
                    continue
                frozen = check.frozen
                self._gate()
                evaluation = self.tools.evaluate_candidate(program, frozen_contract=None)
                draft.verdict = evaluation.verdict.value
                draft.feedback = evaluation.feedback
                draft.detail["evaluation"] = _evaluation_dict(evaluation)
                if evaluation.verdict not in _ADOPTABLE:
                    self._remember(program, evaluation.feedback)
                    continue
                self._gate()
                vacuity = self.tools.check_contract_vacuity(frozen, program)
                draft.detail["vacuity"] = {"status": vacuity.status.value, "reason": vacuity.reason}
                if not vacuity.ok:
                    draft.feedback = vacuity.reason
                    self._remember(program, vacuity.reason)
                    continue
                review = self._review(frozen, draft)
                if review.state is ReviewState.DECLINED:
                    feedback = DECLINED_FEEDBACK
                    if review.comment:
                        feedback += f"\nReviewer comment: {review.comment}"
                    draft.feedback = feedback
                    self._remember(program, feedback)
                    last_declined = True
                    continue
                draft.adopted = True
                self.frozen, self.review = frozen, review
                self.current, self.current_eval = program, evaluation
                # The Prover and Corrector work under the frozen contract; Translator feedback such as
                # "write the contract again" would contradict their rules, so their history starts empty.
                self.history.clear()
                return

    # -- the repair loop -----------------------------------------------------------------------

    def _fuzz_current(self) -> FuzzVerdict:
        source = self.current
        assert source is not None and self.oracle_id is not None
        digest = text_sha256(source)
        if digest in self.fuzz_cache:
            return self.fuzz_cache[digest]
        with self._step("fuzz") as draft:
            draft.candidate_sha256 = digest
            self._gate()
            with TemporaryDirectory(prefix="dafny-agents-fuzz-") as directory:
                path = Path(directory) / CANDIDATE_NAME
                path.write_bytes(source.encode("utf-8", errors="surrogatepass"))
                result = self.tools.fuzz_program(
                    path, self.oracle_id, random_count=self.config.fuzz_random_count,
                    seed=self.config.fuzz_seed)
            verdict = classify_fuzzing(result, ORACLE_RULES[self.oracle_id])
            draft.verdict = verdict.outcome.value
            draft.fuzz = verdict.summary
            self.fuzz_cache[digest] = verdict
            if verdict.outcome is FuzzOutcome.HARNESS_ERROR:
                raise _Stop(PipelineStatus.EVALUATION_ERROR, "the fuzzing harness failed")
        return verdict

    def _current_diagnostics(self) -> tuple:
        if self.current_eval is None or self.current_eval.outcome is None or self.current is None:
            return ()
        return diagnostics_view(self.current_eval.outcome, self.current)

    def _success(self, fuzz: FuzzVerdict | None) -> tuple[PipelineStatus, str]:
        if self.review is None or not self.review.reviewed:
            return PipelineStatus.VERIFIED_UNREVIEWED_CONTRACT, "no approval matches the frozen contract"
        if fuzz is None:
            return PipelineStatus.VERIFIED_UNTESTED, "execution was not allowed"
        if fuzz.outcome is FuzzOutcome.PASSED:
            return PipelineStatus.VERIFIED_AND_TESTED, "verified and fuzzing passed"
        return PipelineStatus.VERIFIED_UNTESTED, f"fuzzing: {fuzz.outcome.value}"

    def _prove(self, escalate_check: bool) -> bool:
        """One Prover attempt; returns True when ruling 6 sends the next step to the Corrector."""
        before = self.current
        assert before is not None and self.current_eval is not None
        with self._step("prove", "prover") as draft:
            task = AgentInput(self.requirements, None, before, self.frozen,
                              diagnostics=self._current_diagnostics(), history=tuple(self.history))
            result = self._call(self.prover, task, draft)
            if result.status is not AgentStatus.PROPOSED:
                draft.feedback = result.error or "The reply could not be used."
                self._remember(None, draft.feedback)
                return False
            program = result.response.program
            self._store(draft, program)
            evaluation, feedback = self._evaluate_proposal(program, draft, preserve=before)
            self._remember(program, feedback)
            escalate = False
            if evaluation.verdict in _ADOPTABLE:
                if (escalate_check and evaluation.verdict is CandidateVerdict.VERIFICATION_FAILED
                        and _postcondition_sites(self.current_eval, before)
                        & _postcondition_sites(evaluation, program)):
                    escalate = True
                    draft.detail["escalate_to_corrector"] = (
                        "same postcondition failure after a Prover attempt")
                draft.adopted = True
                self.current, self.current_eval = program, evaluation
            return escalate

    def _correct(self, failures: tuple[FuzzFailureView, ...]) -> bool:
        """One Corrector attempt; returns True when a proposal was adopted."""
        before = self.current
        assert before is not None
        with self._step("correct", "corrector") as draft:
            draft.detail["fuzz_failures_shown"] = len(failures)
            task = AgentInput(self.requirements, None, before, self.frozen,
                              diagnostics=self._current_diagnostics(), fuzz_failures=failures,
                              history=tuple(self.history))
            result = self._call(self.corrector, task, draft)
            if result.status is not AgentStatus.PROPOSED:
                draft.feedback = result.error or "The reply could not be used."
                self._remember(None, draft.feedback)
                return False
            response = result.response
            draft.diagnosis = response.diagnosis.value
            if self.first_diagnosis is None:
                self.first_diagnosis = response.diagnosis
            if response.diagnosis is Diagnosis.CONTRACT_SUSPECT:
                if response.program is not None:  # ruling 11: recorded, never adopted or evaluated
                    self._store(draft, response.program)
                raise _Stop(PipelineStatus.NEEDS_CONTRACT_REVIEW, "the Corrector reported contract_suspect")
            program = response.program
            self._store(draft, program)
            evaluation, feedback = self._evaluate_proposal(program, draft, preserve=None)
            self._remember(program, feedback)
            if evaluation.verdict in _ADOPTABLE:
                draft.adopted = True
                self.current, self.current_eval = program, evaluation
                self.adopted_diagnosis = response.diagnosis
                return True
            return False

    def _repair_loop(self) -> tuple[PipelineStatus, str]:
        escalate = False
        while True:
            assert self.current_eval is not None
            verified = self.current_eval.verdict is CandidateVerdict.VERIFIED
            fuzz = self._fuzz_current() if self.config.allow_execution else None
            failures = fuzz.views if fuzz is not None and fuzz.outcome is FuzzOutcome.FAILURES else ()
            if verified and not failures:
                return self._success(fuzz)
            no_signal = fuzz is None or fuzz.outcome is FuzzOutcome.UNAVAILABLE
            prover_left = self.tracker.attempts_left("prover") > 0
            corrector_left = self.tracker.attempts_left("corrector") > 0
            use_prover = not failures and prover_left and (not escalate or not corrector_left)
            if use_prover:
                escalate = self._prove(escalate_check=no_signal)
                continue
            if not corrector_left:
                if verified:
                    return PipelineStatus.VERIFIED_BUT_WRONG, "verified, but fuzzing found failures"
                raise _Stop(PipelineStatus.BUDGET_EXHAUSTED, Limit.CORRECTOR_ATTEMPTS.value)
            if self._correct(failures):
                escalate = False

    # -- the whole run -------------------------------------------------------------------------

    def _final_status(self, stop: _Stop) -> tuple[PipelineStatus, str]:
        """A run that stops for budget while its program verifies but fails fuzzing is VERIFIED_BUT_WRONG."""
        if stop.status is PipelineStatus.BUDGET_EXHAUSTED and self.current is not None:
            if self.current_eval is not None and self.current_eval.verdict is CandidateVerdict.VERIFIED:
                fuzz = self.fuzz_cache.get(text_sha256(self.current))
                if fuzz is not None and fuzz.outcome is FuzzOutcome.FAILURES:
                    return (PipelineStatus.VERIFIED_BUT_WRONG,
                            f"verified, but fuzzing found failures ({stop.reason})")
        return stop.status, stop.reason

    def execute(self) -> PipelineResult:
        status: PipelineStatus | None = None
        reason: str | None = None
        error: BaseException | None = None
        try:
            if self.mode == "repair":
                self._accept_input()
            else:
                self._translate()
            status, reason = self._repair_loop()
        except _Stop as stop:
            status, reason = self._final_status(stop)
        except BaseException as exc:  # ProviderConfigError and programming errors: record, then raise
            error = exc
            raise
        finally:
            result = self._finish(status, reason, error)
        return result

    def _scored_diagnosis(self) -> Diagnosis | None:
        return self.adopted_diagnosis or self.first_diagnosis

    def _finish(self, status: PipelineStatus | None, reason: str | None,
                error: BaseException | None) -> PipelineResult:
        final = self.current
        if final is not None:
            self.recorder.write_final(final)
        fuzz = self.fuzz_cache.get(text_sha256(final)) if final is not None else None
        tested = fuzz is not None and fuzz.outcome is FuzzOutcome.PASSED
        reviewed = self.review is not None and self.review.reviewed
        diagnosis = self._scored_diagnosis()
        wall = self.tracker.elapsed()
        inputs: dict[str, object] = {
            "mode": self.mode,
            "source_sha256": None if self.source is None else text_sha256(self.source),
            "candidate_text": self.source,
            "requirements_sha256": None if self.requirements is None else text_sha256(self.requirements),
            "signature_sha256": None if self.signature is None else text_sha256(self.signature),
            "oracle_id": self.oracle_id,
        }
        self.recorder.write_run({
            "record_version": records.RECORD_VERSION,
            "run_id": self.run_id,
            "mode": self.mode,
            "started_at": self.started_at.isoformat(),
            "finished_at": self.tools.now().isoformat(),
            "status": None if status is None else status.value,
            "reason": reason,
            "error": None if error is None else type(error).__name__,
            "inputs": inputs,
            "settings": {
                "allow_execution": self.config.allow_execution,
                "fuzz_random_count": self.config.fuzz_random_count,
                "fuzz_seed": self.config.fuzz_seed,
                "approvals_supplied": len(self.config.approvals),
                "reviewer_available": self.config.reviewer is not None,
                "prover_hints": self.config.prover_hints,
                "max_output_tokens": self.config.max_output_tokens,
            },
            "budget": asdict(self.config.budget),
            "git_commit": self.tools.git_commit(),
            "dafny_version": self.tools.dafny_version(),
            "llm": settings_dict(self.provider.settings),
            "frozen_contract": None if self.frozen is None else _contract_dict(self.frozen),
            "review": None if self.review is None else self.review.to_dict(),
            "contract_reviewed": reviewed,
            "tested": tested,
            "final_fuzz": None if fuzz is None else fuzz.summary,
            "diagnosis": None if diagnosis is None else diagnosis.value,
            "final_sha256": None if final is None else text_sha256(final),
            "totals": {
                "model_calls": self.tracker.model_calls,
                "input_tokens": self.tracker.input_tokens,
                "output_tokens": self.tracker.output_tokens,
                "total_tokens": self.tracker.total_tokens,
                "estimated_calls": self.tracker.estimated_calls,
                "attempts": dict(self.tracker.attempts),
                "wall_seconds": wall,
            },
        })
        return PipelineResult(
            status=status if status is not None else PipelineStatus.EVALUATION_ERROR,
            final_source=final,
            frozen_contract=self.frozen,
            attempts=sum(self.tracker.attempts.values()),
            usage=self.tracker.usage,
            run_dir=self.recorder.run_dir,
            reason=reason,
            contract_reviewed=reviewed,
            tested=tested,
            model_calls=self.tracker.model_calls,
            diagnosis=diagnosis,
            wall_seconds=wall,
        )
