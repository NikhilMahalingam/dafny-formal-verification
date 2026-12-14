"""Evaluator-only contract adequacy: compare a translated contract with the reference (06.2).

This module reads ground truth (a reference contract and, for supporting evidence, the
reference and buggy bodies). It must never be imported by ``dafny_agents.agents`` or by any
code that builds a prompt, and none of its output is shown to a model.

For a reference contract R (precondition Rp, postcondition Rq) and a translated contract C
(Cp, Cq) over the same signature, four properties are checked:

* ``domain_covered``: ``Rp ==> Cp`` (C accepts every input the requirements allow);
* ``not_too_weak``: ``Rp && Cp && Cq ==> Rq`` (C rejects every result the requirements forbid);
* ``not_too_strong``: ``Rp && Cp && Rq ==> Cq`` (C accepts every correct result);
* ``frame``: C's ``modifies`` frame expressions are a subset of R's (syntactic).

Each implication is one lemma, verified alone in a scratch directory with both contracts'
helper definitions renamed apart. A property FAILS only when Dafny verified everything else
in that file and reported nothing but the lemma's postcondition: Dafny **could not prove**
the implication. That is not a formal refutation (an equivalent contract with awkward
quantifiers can fail the same way), so a FAILS verdict deserves a human look. Every other
problem (parse, resolution, well-formedness, timeout, tool) is INCONCLUSIVE, as are
contracts that use ``old``-style two-state constructs or ``modifies`` clauses (out of scope
for v1). The verdict is ADEQUATE only when all four properties hold.

Body transplants (the reference and buggy bodies under C) are recorded as supporting
evidence only; they never change the verdict.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from tempfile import TemporaryDirectory

from .._dafny_process import check_timeout
from ..safeguards.specification import (
    FrozenSpecification,
    SpecificationError,
    _declarations,  # the 05.1 tokenizer helpers: pure Python, comments and literals skipped
    _matching_delimiters,
    _tokenize,
    freeze_specification,
)
from ..verification.diagnostics import VerificationOutcome, VerificationStatus
from ..verification.method_log import CORRECTNESS, MethodLogOutcome, verify_with_method_log

SCRATCH_NAME = "adequacy.dfy"
DOMAIN_LEMMA = "Adequacy_DomainCovered"
WEAK_LEMMA = "Adequacy_NotTooWeak"
STRONG_LEMMA = "Adequacy_NotTooStrong"
REFERENCE_PREFIX = "Ref_"
CANDIDATE_PREFIX = "Cand_"
TWO_STATE_REASON = (
    "A contract uses old, unchanged, fresh or another two-state construct (out of scope for v1)."
)
MODIFIES_REASON = (
    "A contract has a modifies clause, so one-state lemmas would be unsound (out of scope for v1)."
)

_TWO_STATE = frozenset({"old", "unchanged", "fresh", "allocated", "twostate"})
_OPENERS = frozenset({"(", "[", "{"})
_CLOSERS = frozenset({")", "]", "}"})


class AdequacyVerdict(StrEnum):
    ADEQUATE = "adequate"  # all four properties hold
    INADEQUATE = "inadequate"  # at least one property fails
    INCONCLUSIVE = "inconclusive"  # none fails, but at least one could not be decided


class AdequacyProperty(StrEnum):
    DOMAIN_COVERED = "domain_covered"  # failure: precondition too strong
    NOT_TOO_WEAK = "not_too_weak"  # failure: C accepts results the requirements forbid
    NOT_TOO_STRONG = "not_too_strong"  # failure: C rejects correct results
    FRAME = "frame"  # failure: C may modify state R may not


class PropertyStatus(StrEnum):
    HOLDS = "holds"
    FAILS = "fails"  # Dafny could not prove the lemma and reported nothing else
    INCONCLUSIVE = "inconclusive"


@dataclass(frozen=True)
class PropertyResult:
    property: AdequacyProperty
    status: PropertyStatus
    reason: str
    outcome: VerificationOutcome | None = None  # the lemma's verification, when Dafny ran


@dataclass(frozen=True)
class TransplantEvidence:
    """Supporting evidence only. ``None`` means the run was skipped or could not be read."""

    reference_body_verified: bool | None  # the reference body under C (expected: True)
    buggy_body_verified: bool | None  # the buggy body under C (expected: False)


@dataclass(frozen=True)
class AdequacyReport:
    verdict: AdequacyVerdict
    properties: tuple[PropertyResult, ...]
    reason: str
    reference_sha256: str | None  # FrozenSpecification.sha256 of each side, when frozen
    candidate_sha256: str | None
    transplant: TransplantEvidence | None = None
    error: str | None = None  # raw freeze error, for the record

    @property
    def adequate(self) -> bool:
        return self.verdict is AdequacyVerdict.ADEQUATE

    @property
    def failed(self) -> tuple[AdequacyProperty, ...]:
        return tuple(item.property for item in self.properties if item.status is PropertyStatus.FAILS)

    def status(self, prop: AdequacyProperty) -> PropertyStatus:
        return next(item.status for item in self.properties if item.property is prop)


@dataclass(frozen=True)
class LemmaResult:
    status: PropertyStatus
    reason: str
    outcome: VerificationOutcome | None


LemmaRunner = Callable[[str, str, float], LemmaResult]  # (source, lemma name, timeout)


class ComparisonUnavailable(Exception):
    """The comparison cannot be built; the message is the inconclusive reason."""


@dataclass(frozen=True)
class _Contract:
    requires: tuple[str, ...]  # renamed expressions, keyword removed
    ensures: tuple[str, ...]
    frame: tuple[tuple[str, ...], ...]  # token texts of each modifies frame expression (original names)
    clauses: tuple[str, ...]  # renamed clauses with their keyword, for transplants
    helpers: tuple[str, ...]  # renamed helper definitions
    two_state: bool


@dataclass(frozen=True)
class ContractComparison:
    """Both contracts prepared for the lemmas: helpers renamed apart, clauses split."""

    method_name: str
    signature: str
    parameters: str  # lemma parameters: the method's parameters, then its results
    inputs: str  # the method's parameters only
    reference: _Contract
    candidate: _Contract
    reference_names: dict[str, str]  # reference helper name -> renamed

    @property
    def prelude(self) -> str:
        return "\n\n".join([*self.reference.helpers, *self.candidate.helpers])


# Pure-Python preparation --------------------------------------------------------------------------


def _texts(text: str) -> list[str]:
    return [token.text for token in _tokenize(text)]


def _words(text: str) -> set[str]:
    return {token.text for token in _tokenize(text) if token.text[:1].isalpha()}


def _fresh(prefix: str, name: str, used: set[str]) -> str:
    candidate = prefix + name
    counter = 0
    while candidate in used:
        counter += 1
        candidate = f"{prefix}{counter}_{name}"
    used.add(candidate)
    return candidate


def rename_identifiers(text: str, names: dict[str, str]) -> str:
    """Replace identifier tokens (not member names after ``.``); comments and spacing are kept."""
    tokens = _tokenize(text)
    parts = []
    position = 0
    for index, token in enumerate(tokens):
        if token.text in names and not (index > 0 and tokens[index - 1].text == "."):
            parts.append(text[position:token.start])
            parts.append(names[token.text])
            position = token.end
    parts.append(text[position:])
    return "".join(parts)


def _signature_parts(signature: str) -> tuple[str, str]:
    """(parameters, results) text of ``method Name(params) [returns (results)]``."""
    tokens = _tokenize(signature)
    pairs = _matching_delimiters(tokens)
    if len(tokens) < 4 or tokens[0].text != "method" or tokens[2].text != "(":
        raise ComparisonUnavailable("The signature has type parameters, attributes or an unexpected form.")
    close = pairs[2]
    inputs = signature[tokens[2].end:tokens[close].start].strip()
    rest = tokens[close + 1:]
    if not rest:
        return inputs, ""
    if len(rest) >= 2 and rest[0].text == "returns" and rest[1].text == "(":
        returns_close = pairs[close + 2]
        if returns_close == len(tokens) - 1:
            return inputs, signature[tokens[close + 2].end:tokens[returns_close].start].strip()
    raise ComparisonUnavailable("The signature has an unexpected form after its parameters.")


def _frame_expressions(expression: str) -> tuple[tuple[str, ...], ...]:
    """Top-level comma-separated parts of a ``modifies`` clause, as token texts."""
    parts: list[list[str]] = [[]]
    depth = 0
    for token in _tokenize(expression):
        if token.text in _CLOSERS:
            depth -= 1
        if token.text == "," and depth == 0:
            parts.append([])
        else:
            parts[-1].append(token.text)
        if token.text in _OPENERS:
            depth += 1
    return tuple(tuple(part) for part in parts if part)


def _contract(frozen: FrozenSpecification, names: dict[str, str]) -> _Contract:
    requires, ensures, frame, clauses = [], [], [], []
    words: set[str] = set()
    for kind, text in frozen.clauses:
        tokens = _tokenize(text)
        expression = text[tokens[0].end:].strip()
        words |= {token.text for token in tokens}
        clauses.append(rename_identifiers(text, names))
        if kind == "requires":
            requires.append(rename_identifiers(expression, names))
        elif kind == "ensures":
            ensures.append(rename_identifiers(expression, names))
        elif kind == "modifies":
            frame.extend(_frame_expressions(expression))
    helpers = []
    for _, text in frozen.dependencies:
        words |= {token.text for token in _tokenize(text)}
        helpers.append(rename_identifiers(text, names))
    return _Contract(
        tuple(requires), tuple(ensures), tuple(frame), tuple(clauses), tuple(helpers),
        two_state=bool(words & _TWO_STATE),
    )


def prepare_comparison(
    reference: FrozenSpecification, candidate: FrozenSpecification
) -> ContractComparison:
    """Split and rename both contracts. Raises ``ComparisonUnavailable`` (its message is the
    inconclusive reason) when the signatures differ, have an unsupported form or cannot be split."""
    try:
        if _texts(reference.signature) != _texts(candidate.signature):
            raise ComparisonUnavailable("The translated signature differs from the reference signature.")
        inputs, results = _signature_parts(reference.signature)
        used: set[str] = set()
        for frozen in (reference, candidate):
            used |= _words(frozen.signature)
            for _, text in (*frozen.clauses, *frozen.dependencies):
                used |= _words(text)
        reference_names = {name: _fresh(REFERENCE_PREFIX, name, used) for name, _ in reference.dependencies}
        candidate_names = {name: _fresh(CANDIDATE_PREFIX, name, used) for name, _ in candidate.dependencies}
        return ContractComparison(
            method_name=reference.method_name,
            signature=reference.signature,
            parameters=", ".join(part for part in (inputs, results) if part),
            inputs=inputs,
            reference=_contract(reference, reference_names),
            candidate=_contract(candidate, candidate_names),
            reference_names=reference_names,
        )
    except (SpecificationError, IndexError, KeyError) as exc:
        raise ComparisonUnavailable(f"The contracts could not be split: {exc}") from None


def lemma_source(prelude: str, name: str, parameters: str, requires: tuple[str, ...],
                 ensures: tuple[str, ...]) -> str:
    """One scratch file: the renamed helpers, then a lemma with an empty body."""
    lines = [f"lemma {name}({parameters})"]
    lines += [f"  requires {expression}" for expression in requires]
    lines += [f"  ensures {expression}" for expression in ensures]
    lines += ["{", "}"]
    lemma = "\n".join(lines) + "\n"
    return f"{prelude}\n\n{lemma}" if prelude.strip() else lemma


def adequacy_lemmas(comparison: ContractComparison) -> dict[AdequacyProperty, tuple[str, str] | None]:
    """(lemma name, scratch source) per logical property; None when the conclusion is empty."""
    r, c = comparison.reference, comparison.candidate
    plans = {
        AdequacyProperty.DOMAIN_COVERED: (DOMAIN_LEMMA, comparison.inputs, r.requires, c.requires),
        AdequacyProperty.NOT_TOO_WEAK: (
            WEAK_LEMMA, comparison.parameters, (*r.requires, *c.requires, *c.ensures), r.ensures),
        AdequacyProperty.NOT_TOO_STRONG: (
            STRONG_LEMMA, comparison.parameters, (*r.requires, *c.requires, *r.ensures), c.ensures),
    }
    return {
        prop: (name, lemma_source(comparison.prelude, name, parameters, premises, conclusion))
        if conclusion else None
        for prop, (name, parameters, premises, conclusion) in plans.items()
    }


def frame_result(comparison: ContractComparison) -> PropertyResult:
    """Syntactic frame check: every C frame expression must occur among R's."""
    extra = [part for part in comparison.candidate.frame if part not in comparison.reference.frame]
    if extra:
        shown = ", ".join(" ".join(part) for part in extra)
        return PropertyResult(AdequacyProperty.FRAME, PropertyStatus.FAILS,
                              f"The translated contract may modify {shown}, which the reference may not.")
    return PropertyResult(AdequacyProperty.FRAME, PropertyStatus.HOLDS,
                          "The translated frame is a subset of the reference frame.")


def classify_lemma_run(run: MethodLogOutcome, lemma: str) -> LemmaResult:
    """HOLDS, FAILS (only the lemma's postcondition failed) or INCONCLUSIVE (anything else)."""
    outcome = run.outcome
    if outcome.status is VerificationStatus.VERIFIED and run.method_verified(lemma):
        return LemmaResult(PropertyStatus.HOLDS, "Dafny proved the lemma.", outcome)
    if outcome.status is VerificationStatus.VERIFICATION_FAILED and run.methods is not None:
        failed = [row for row in run.methods if not row.passed]
        only_lemma = bool(failed) and all(row.name == lemma and row.kind == CORRECTNESS for row in failed)
        only_postconditions = bool(outcome.diagnostics) and all(
            item.category == "postcondition" for item in outcome.diagnostics)
        if only_lemma and only_postconditions:
            return LemmaResult(PropertyStatus.FAILS, "Dafny could not prove the lemma's conclusion.", outcome)
    return LemmaResult(
        PropertyStatus.INCONCLUSIVE,
        f"The lemma could not be decided (Dafny status {outcome.status.value}).",
        outcome,
    )


def _verify_scratch(source: str, timeout: float) -> MethodLogOutcome:
    with TemporaryDirectory(prefix="dafny-adequacy-") as directory:
        path = Path(directory) / SCRATCH_NAME
        path.write_bytes(source.encode("utf-8"))
        return verify_with_method_log(path, timeout=timeout)


def run_lemma(source: str, lemma: str, timeout: float) -> LemmaResult:
    """Verify one scratch file with Dafny and classify the lemma's result."""
    return classify_lemma_run(_verify_scratch(source, timeout), lemma)


# The comparison -----------------------------------------------------------------------------------


def _all_inconclusive(reason: str) -> tuple[PropertyResult, ...]:
    return tuple(PropertyResult(prop, PropertyStatus.INCONCLUSIVE, reason) for prop in AdequacyProperty)


def _verdict(properties: tuple[PropertyResult, ...]) -> tuple[AdequacyVerdict, str]:
    failed = [item.property.value for item in properties if item.status is PropertyStatus.FAILS]
    if failed:
        return AdequacyVerdict.INADEQUATE, "Failed: " + ", ".join(failed) + "."
    open_ = [item.property.value for item in properties if item.status is not PropertyStatus.HOLDS]
    if open_:
        return AdequacyVerdict.INCONCLUSIVE, "Undecided: " + ", ".join(open_) + "."
    return AdequacyVerdict.ADEQUATE, "All four properties hold."


def _report(properties: tuple[PropertyResult, ...], reference: FrozenSpecification | None,
            candidate: FrozenSpecification | None, *, reason: str | None = None,
            error: str | None = None) -> AdequacyReport:
    verdict, summary = _verdict(properties)
    return AdequacyReport(
        verdict, properties, reason or summary,
        reference.sha256 if reference else None, candidate.sha256 if candidate else None, error=error,
    )


def compare_contracts(
    reference: FrozenSpecification,
    candidate: FrozenSpecification,
    *,
    timeout: float = 60,
    runner: LemmaRunner = run_lemma,
) -> AdequacyReport:
    """Classify ``candidate`` against ``reference``. Only ``runner`` touches Dafny."""
    check_timeout(timeout)
    try:
        comparison = prepare_comparison(reference, candidate)
    except ComparisonUnavailable as exc:
        return _report(_all_inconclusive(str(exc)), reference, candidate, reason=str(exc))

    frame = frame_result(comparison)
    scope = None
    if comparison.reference.two_state or comparison.candidate.two_state:
        scope = TWO_STATE_REASON
    elif comparison.reference.frame or comparison.candidate.frame:
        scope = MODIFIES_REASON

    results = []
    for prop, lemma in adequacy_lemmas(comparison).items():
        if scope is not None:
            results.append(PropertyResult(prop, PropertyStatus.INCONCLUSIVE, scope))
        elif lemma is None:
            results.append(PropertyResult(prop, PropertyStatus.HOLDS, "The conclusion is empty (true)."))
        else:
            name, source = lemma
            result = runner(source, name, timeout)
            results.append(PropertyResult(prop, result.status, result.reason, result.outcome))
    results.append(frame)
    properties = tuple(results)
    reason = None if scope is None else f"{_verdict(properties)[1]} {scope}"
    return _report(properties, reference, candidate, reason=reason)


# Supporting evidence ------------------------------------------------------------------------------


def method_body(source: str) -> str:
    """The braces-included body of the single method in ``source`` (pure Python).

    Raises ``SpecificationError`` when the source is outside the 05.1 layout.
    """
    tokens = _tokenize(source)
    declarations = _declarations(tokens, _matching_delimiters(tokens))
    method = next(decl for decl in declarations if decl.kind == "method")
    return source[method.body.start:method.body.end]


def transplant_source(comparison: ContractComparison, body: str) -> str:
    """C's helpers, signature and clauses with ``body`` (from the reference side) underneath."""
    clauses = (f"  {clause.strip()}" for clause in comparison.candidate.clauses)
    header = "\n".join([comparison.signature, *clauses])
    renamed_body = rename_identifiers(body, comparison.reference_names)
    prelude = comparison.prelude
    method = f"{header}\n{renamed_body}\n"
    return f"{prelude}\n\n{method}" if prelude.strip() else method


def _transplant_verified(
    comparison: ContractComparison, source: str | None, timeout: float
) -> bool | None:
    if source is None:
        return None
    try:
        body = method_body(source)
        run = _verify_scratch(transplant_source(comparison, body), timeout)
    except (SpecificationError, StopIteration):
        return None
    status = run.outcome.status
    verified = run.method_verified(comparison.method_name)
    if status is VerificationStatus.VERIFIED and verified:
        return True
    if status is VerificationStatus.VERIFICATION_FAILED and verified is False:
        return False
    return None


def transplant_evidence(
    reference: FrozenSpecification, candidate: FrozenSpecification, reference_source: str,
    buggy_source: str | None = None, *, timeout: float = 60,
) -> TransplantEvidence | None:
    """Run the reference body (and the buggy body, if given) under C. Never decisive."""
    try:
        comparison = prepare_comparison(reference, candidate)
    except ComparisonUnavailable:
        return None
    return TransplantEvidence(
        _transplant_verified(comparison, reference_source, timeout),
        _transplant_verified(comparison, buggy_source, timeout),
    )


def check_contract_adequacy(
    reference_source: str,
    candidate_source: str,
    *,
    buggy_source: str | None = None,
    transplant: bool = True,
    timeout: float = 60,
    runner: LemmaRunner = run_lemma,
) -> AdequacyReport:
    """Freeze both programs, compare their contracts and, optionally, record transplant evidence.

    A program that cannot be frozen makes every property INCONCLUSIVE; the raw freeze error is
    kept in ``error`` for the record.
    """
    check_timeout(timeout)
    try:
        reference = freeze_specification(reference_source)
    except SpecificationError as exc:
        reason = "The reference program's contract could not be frozen."
        return _report(_all_inconclusive(reason), None, None, reason=reason, error=str(exc))
    try:
        candidate = freeze_specification(candidate_source)
    except SpecificationError as exc:
        reason = "The translated program's contract could not be frozen."
        return _report(_all_inconclusive(reason), reference, None, reason=reason, error=str(exc))
    report = compare_contracts(reference, candidate, timeout=timeout, runner=runner)
    if not transplant:
        return report
    evidence = transplant_evidence(reference, candidate, reference_source, buggy_source, timeout=timeout)
    return replace(report, transplant=evidence)
