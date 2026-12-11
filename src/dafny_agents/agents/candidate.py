"""Candidate evaluation shared by every agent and the orchestrator (06.1).

``evaluate_candidate`` runs, in order and stopping at the first rejection: the integrity
check, the executable fingerprint (when preservation is required), the frozen-contract
check and Dafny on ``candidate.dfy`` in a temporary directory. The first two are pure
Python, so a rejection there never starts Dafny.

``feedback`` is model-safe: it is built only from ``diagnostics_view`` output, the
change labels of the contract check, the (path-free) integrity violations and fixed
messages. Raw output, error strings and temporary paths stay in the record.
"""

from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from .._dafny_process import check_timeout
from ..safeguards.integrity import IntegrityCheck, check_integrity, executable_fingerprint
from ..safeguards.specification import (
    FrozenSpecification,
    SpecificationCheck,
    SpecificationError,
    _tokenize,  # the 05.1 tokenizer: comments and literals skipped, pure Python
    check_specification,
)
from ..verification.diagnostics import VerificationOutcome, VerificationStatus
from ..verification.method_log import CORRECTNESS, MethodLogOutcome, verify_with_method_log
from .messages import CANDIDATE_NAME, FEEDBACK_MAX_BYTES, diagnostics_view, truncate_utf8
from .prompting import contract_text, render_diagnostics


class CandidateVerdict(StrEnum):
    VERIFIED = "verified"
    CONTRACT_CHANGED = "contract_changed"  # check_specification found a real difference
    CONTRACT_CHECK_UNAVAILABLE = "contract_check_unavailable"  # resolve, timeout or tool problem
    INTEGRITY_VIOLATION = "integrity_violation"
    EXECUTABLE_CHANGED = "executable_changed"  # only when preservation was required
    SYNTAX_ERROR = "syntax_error"
    RESOLUTION_ERROR = "resolution_error"
    VERIFICATION_FAILED = "verification_failed"
    NO_OBLIGATIONS = "no_obligations"  # the target method has no verified row in the method log
    TIMEOUT = "timeout"
    TOOL_ERROR = "tool_error"
    UNKNOWN = "unknown"  # unclassified or inconsistent result; fails closed, never adopted


@dataclass(frozen=True)
class CandidateEvaluation:
    """The verdict on one candidate plus everything that led to it."""

    verdict: CandidateVerdict
    source_sha256: str
    specification: SpecificationCheck | None  # None when the contract was not checked
    integrity: IntegrityCheck
    outcome: VerificationOutcome | None  # None when rejected before Dafny
    feedback: str  # model-safe text for the next attempt
    target_method: str | None = None  # the method whose per-method result decided VERIFIED


INTEGRITY_FEEDBACK = "The program uses constructs that are not allowed"
EXECUTABLE_FEEDBACK = (
    "The executable statements changed. Only add or change loop invariants, loop decreases "
    "clauses and assert statements; keep every other statement exactly as it was."
)
EXECUTABLE_UNCOMPARABLE_FEEDBACK = (
    "The executable statements could not be compared with the original program, so the "
    "program was not accepted. Keep every statement of the original exactly as it was."
)
CONTRACT_FEEDBACK = (
    "Keep the method signature, its requires, ensures, modifies, reads and decreases clauses "
    "and every helper definition exactly as given."
)
CONTRACT_UNAVAILABLE_FEEDBACK = (
    "The program could not be parsed and resolved for the contract check, so it was not "
    "verified. Return a single standalone method, plus any given helper definitions, that "
    "Dafny 4.11 accepts."
)
ENCODING_FEEDBACK = f"{CANDIDATE_NAME} could not be written as UTF-8 text."
VERIFIED_FEEDBACK = "Dafny verified the program."
NO_TARGET_FEEDBACK = (
    "Dafny verified the file but no single standalone method was found, so nothing was proved."
)
TIMEOUT_FEEDBACK = "Verification timed out. Simplify the proof or the program."
TOOL_ERROR_FEEDBACK = (
    "The verifier failed for reasons unrelated to the program, so the program was not verified."
)
UNKNOWN_FEEDBACK = "The verifier's result could not be interpreted, so the program was not accepted."
_STATUS_FEEDBACK = {
    VerificationStatus.SYNTAX_ERROR: (CandidateVerdict.SYNTAX_ERROR, "Dafny could not parse the program."),
    VerificationStatus.RESOLUTION_ERROR: (
        CandidateVerdict.RESOLUTION_ERROR, "Dafny reported name or type errors."),
    VerificationStatus.VERIFICATION_FAILED: (
        CandidateVerdict.VERIFICATION_FAILED, "Dafny could not verify the program."),
    VerificationStatus.TIMEOUT: (CandidateVerdict.TIMEOUT, TIMEOUT_FEEDBACK),
}


def _no_obligations_feedback(method: str) -> str:
    return (
        f"Dafny reported no verified result for method {method}: its body proves nothing. "
        "Give it a body that implements the requirements and satisfies the contract."
    )


def _bounded(text: str) -> str:
    return truncate_utf8(text, FEEDBACK_MAX_BYTES)


def find_target_method(source: str) -> str | None:
    """The name of the single ``method`` declared in ``source``, or None.

    Pure Python, with comments and string literals skipped (the 05.1 tokenizer).
    """
    try:
        tokens = _tokenize(source)
    except SpecificationError:
        return None
    names = {
        tokens[index + 1].text
        for index, token in enumerate(tokens[:-1])
        if token.text == "method"
    }
    return names.pop() if len(names) == 1 else None


def _source_digest(source: str) -> str:
    return sha256(source.encode("utf-8", errors="surrogatepass")).hexdigest()


def _run_dafny_on(source: str, timeout: float) -> MethodLogOutcome | None:
    """Verify ``source`` as ``candidate.dfy`` in a fresh directory; None if it can't be written."""
    try:
        data = source.encode("utf-8")
    except UnicodeEncodeError:
        return None
    with TemporaryDirectory(prefix="dafny-candidate-") as directory:
        path = Path(directory) / CANDIDATE_NAME
        path.write_bytes(data)  # byte-exact, so diagnostic lines index the same source
        return verify_with_method_log(path, timeout=timeout)


def _verdict_from_dafny(
    run: MethodLogOutcome, source: str, target: str | None
) -> tuple[CandidateVerdict, str]:
    outcome = run.outcome
    if outcome.status is VerificationStatus.VERIFIED:
        if target is None:
            return CandidateVerdict.NO_OBLIGATIONS, NO_TARGET_FEEDBACK
        if run.methods is None:
            return CandidateVerdict.UNKNOWN, UNKNOWN_FEEDBACK
        rows = [row for row in run.methods if row.name == target]
        if any(not row.passed for row in rows):  # inconsistent with a verified summary
            return CandidateVerdict.UNKNOWN, UNKNOWN_FEEDBACK
        if not run.method_verified(target):
            return CandidateVerdict.NO_OBLIGATIONS, _no_obligations_feedback(target)
        return CandidateVerdict.VERIFIED, VERIFIED_FEEDBACK
    if outcome.status in _STATUS_FEEDBACK:
        verdict, message = _STATUS_FEEDBACK[outcome.status]
        diagnostics = diagnostics_view(outcome, source)
        if diagnostics:
            message += "\n" + render_diagnostics(diagnostics)
        return verdict, message
    if outcome.status is VerificationStatus.TOOL_ERROR:
        return CandidateVerdict.TOOL_ERROR, TOOL_ERROR_FEEDBACK
    return CandidateVerdict.UNKNOWN, UNKNOWN_FEEDBACK


def evaluate_candidate(
    source: str,
    *,
    frozen_contract: FrozenSpecification | None,
    preserve_executable_of: str | None = None,
    timeout: float = 60,
) -> CandidateEvaluation:
    """Check one complete candidate program and return a verdict with model-safe feedback.

    The target method is ``frozen_contract.method_name`` when a contract is given, else
    the single method in ``source``. ``VERIFIED`` needs Dafny's structured status VERIFIED
    and a passed correctness row for the target in the per-method log.
    """
    check_timeout(timeout)
    digest = _source_digest(source)

    integrity = check_integrity(source)
    if not integrity.ok:
        feedback = f"{INTEGRITY_FEEDBACK}: " + "; ".join(integrity.violations) + "."
        return CandidateEvaluation(
            CandidateVerdict.INTEGRITY_VIOLATION, digest, None, integrity, None, _bounded(feedback),
        )

    if preserve_executable_of is not None:
        try:
            changed = executable_fingerprint(source) != executable_fingerprint(preserve_executable_of)
            feedback = EXECUTABLE_FEEDBACK
        except ValueError:  # e.g. unbalanced delimiters: fail closed
            changed, feedback = True, EXECUTABLE_UNCOMPARABLE_FEEDBACK
        if changed:
            return CandidateEvaluation(
                CandidateVerdict.EXECUTABLE_CHANGED, digest, None, integrity, None, feedback,
            )

    specification = None
    if frozen_contract is not None:
        specification = check_specification(frozen_contract, source)
        if not specification.preserved:
            if specification.error is not None:  # the raw error stays in the record only
                return CandidateEvaluation(
                    CandidateVerdict.CONTRACT_CHECK_UNAVAILABLE, digest, specification, integrity,
                    None, CONTRACT_UNAVAILABLE_FEEDBACK,
                )
            changes = ", ".join(specification.changes) or "unspecified"
            feedback = f"The protected contract changed ({changes}). {CONTRACT_FEEDBACK}"
            return CandidateEvaluation(
                CandidateVerdict.CONTRACT_CHANGED, digest, specification, integrity, None,
                _bounded(feedback),
            )

    run = _run_dafny_on(source, timeout)
    if run is None:
        return CandidateEvaluation(
            CandidateVerdict.SYNTAX_ERROR, digest, specification, integrity, None, ENCODING_FEEDBACK,
        )
    target = None
    if run.outcome.status is VerificationStatus.VERIFIED:
        target = (
            frozen_contract.method_name if frozen_contract is not None else find_target_method(source)
        )
    verdict, feedback = _verdict_from_dafny(run, source, target)
    return CandidateEvaluation(
        verdict, digest, specification, integrity, run.outcome, _bounded(feedback), target,
    )


class VacuityStatus(StrEnum):
    NOT_VACUOUS = "not_vacuous"  # the probe failed: Dafny could not refute the precondition
    VACUOUS = "vacuous"  # the probe verified: the precondition is unsatisfiable
    UNAVAILABLE = "unavailable"  # the probe could not be run or read; never treat as passing


@dataclass(frozen=True)
class VacuityCheck:
    """Result of ``check_contract_vacuity``. ``reason`` is a fixed, path-free sentence."""

    status: VacuityStatus
    reason: str
    outcome: VerificationOutcome | None  # the probe's verification, None if it did not run

    @property
    def ok(self) -> bool:
        """True only when the contract is known not to be vacuous."""
        return self.status is VacuityStatus.NOT_VACUOUS


def contract_probe(frozen: FrozenSpecification) -> str:
    """The frozen contract with the method body replaced by ``assert false;``."""
    return f"{contract_text(frozen)}\n{{\n  assert false;\n}}\n"


def check_contract_vacuity(
    frozen: FrozenSpecification, source: str, *, timeout: float = 60
) -> VacuityCheck:
    """Probe whether ``frozen``'s precondition is unsatisfiable (run once, at freeze time).

    ``source`` is the reviewed program the contract was frozen from; every protected piece
    of ``frozen`` must occur in it verbatim. The probe is rebuilt from ``frozen`` (helper
    definitions, signature and clauses) with the body ``assert false;``. If Dafny proves
    the target method's correctness, the precondition is false and the contract is
    VACUOUS; if that check fails it is NOT_VACUOUS; anything else is UNAVAILABLE.
    """
    check_timeout(timeout)
    pieces = [
        frozen.signature, *(text for _, text in frozen.clauses), *(text for _, text in frozen.dependencies),
    ]
    if not all(piece in source for piece in pieces):
        return VacuityCheck(
            VacuityStatus.UNAVAILABLE, "The frozen contract does not match the given source.", None,
        )
    run = _run_dafny_on(contract_probe(frozen), timeout)
    if run is None:
        return VacuityCheck(VacuityStatus.UNAVAILABLE, "The contract probe could not be written.", None)
    outcome = run.outcome
    rows = [row for row in run.methods or () if row.name == frozen.method_name and row.kind == CORRECTNESS]
    if rows and outcome.status in (VerificationStatus.VERIFIED, VerificationStatus.VERIFICATION_FAILED):
        if all(row.passed for row in rows):
            return VacuityCheck(
                VacuityStatus.VACUOUS,
                "The precondition is unsatisfiable: the method body `assert false;` verifies.",
                outcome,
            )
        if outcome.status is VerificationStatus.VERIFICATION_FAILED:
            return VacuityCheck(
                VacuityStatus.NOT_VACUOUS, "The probe `assert false;` did not verify.", outcome,
            )
    return VacuityCheck(
        VacuityStatus.UNAVAILABLE,
        f"The contract probe could not be verified or read (status {outcome.status.value}).",
        outcome,
    )
