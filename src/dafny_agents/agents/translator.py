"""The Translator: English requirements plus a required signature to a Dafny method (06.2).

A program that passes ``check_translation`` and then ``evaluate_candidate(program,
frozen_contract=None)`` is verified against a contract **the model wrote**. Whether that
contract captures the requirements is a separate question: an evaluator-only comparison
(``dafny_agents.evaluation.contract_adequacy``) or a human review bound to the frozen
contract's ``sha256`` answers it. Nothing in this module reads reference material.
"""

from collections.abc import Sequence
from dataclasses import dataclass

from ..llm.types import ChatMessage
from ..safeguards.integrity import IntegrityCheck, check_integrity
from ..safeguards.specification import (
    FrozenSpecification,
    SpecificationError,
    _matching_delimiters,  # the 05.1 tokenizer helpers: pure Python, comments and literals skipped
    _tokenize,
    freeze_specification,
)
from .base import BaseAgent
from .candidate import INTEGRITY_FEEDBACK
from .messages import FEEDBACK_MAX_BYTES, AgentInput, truncate_utf8
from .prompting import SYSTEM_PREAMBLE, bounded, render_history, render_json_example, render_sections
from .schemas import TranslatorResponse

REQUIREMENTS_MAX_BYTES = 8000
SIGNATURE_MAX_BYTES = 1000

TASK_TEXT = (
    "Write a Dafny program that implements the requirements below and proves that it meets them."
)
RULES_TEXT = """\
- Write exactly one method and give it the required signature, character for character.
- Write requires and ensures clauses that capture the requirements and nothing weaker: every \
input the requirements allow must satisfy the requires clauses, and the ensures clauses must \
accept exactly the results the requirements accept. Do not weaken them to make the proof \
easier, and do not add restrictions that the requirements do not state.
- Implement the method so that Dafny proves the contract. Give every loop invariant clauses \
and a decreases clause.
- You may add top-level function or predicate definitions with bodies and use them in the \
contract. Do not add other methods, lemmas, classes or modules.
- Do not use assume, expect or print statements, attributes such as {:verify false} or \
{:axiom}, or decreases *.
- In assumptions, list each point where the requirements were ambiguous and how you resolved \
it. Use an empty list when there was none."""
EXAMPLE_PROGRAM = """\
method Add(x: int, y: int) returns (sum: int)
  ensures sum == x + y
{
  sum := x + y;
}
"""
EXAMPLE_TEXT = f"""\
Requirements: Given two integers, return their sum.
Required signature: method Add(x: int, y: int) returns (sum: int)
A program that follows the rules:
```dafny
{EXAMPLE_PROGRAM.rstrip()}
```"""

UNBALANCED_FEEDBACK = (
    "The program's brackets, comments or string literals are not balanced, so its method could "
    "not be found."
)
NO_METHOD_FEEDBACK = (
    "The program has no top-level method. Write exactly one top-level method with the required "
    "signature."
)
LAYOUT_FEEDBACK = (
    "The program could not be parsed and resolved as one top-level method with a body plus "
    "optional top-level function or predicate definitions with bodies, so it was not accepted. "
    "Use only that layout, and make sure Dafny 4.11 accepts the program."
)

_CLAUSES = frozenset({"requires", "ensures", "modifies", "reads", "decreases"})
_OPENERS = frozenset({"(", "[", "{"})
_CLOSERS = frozenset({")", "]", "}"})
_MODIFIERS = frozenset({"ghost", "static", "opaque", "abstract", "twostate", "least", "greatest"})


def _many_methods_feedback(count: int) -> str:
    return (
        f"The program declares {count} methods. Write exactly one method, with the required "
        "signature; helper code may only be top-level function or predicate definitions with bodies."
    )


def _signature_feedback(signature: str) -> str:
    return (
        "The method header differs from the required signature. Use this header exactly:\n"
        + bounded(signature.strip(), SIGNATURE_MAX_BYTES)
    )


class TranslatorAgent(BaseAgent[TranslatorResponse]):
    """Proposes a complete program (contract and implementation) from requirements and a signature."""

    name = "translator"
    PROMPT_VERSION = "translator-1"
    response_model = TranslatorResponse

    def build_messages(self, task: AgentInput) -> Sequence[ChatMessage]:
        """System preamble, then requirements, signature, rules, a toy example, history and the
        json example. Raises ``ValueError`` when the requirements or the signature is missing."""
        if not (task.requirements and task.requirements.strip()):
            raise ValueError("The Translator needs the requirements text")
        if not (task.signature and task.signature.strip()):
            raise ValueError("The Translator needs the required method signature")
        signature = bounded(task.signature.strip(), SIGNATURE_MAX_BYTES)
        user = render_sections([
            ("Task", TASK_TEXT),
            ("Requirements", bounded(task.requirements.strip(), REQUIREMENTS_MAX_BYTES)),
            ("Required signature", f"```dafny\n{signature}\n```"),
            ("Rules", RULES_TEXT),
            ("Worked example", EXAMPLE_TEXT),
            ("Earlier attempts", render_history(task.history) if task.history else None),
            ("Reply format", render_json_example(TranslatorResponse.EXAMPLE)),
        ])
        return [ChatMessage("system", SYSTEM_PREAMBLE), ChatMessage("user", user)]


def _depths(tokens: list) -> list[int]:
    depths = []
    depth = 0
    for token in tokens:
        if token.text in _CLOSERS:
            depth -= 1
        depths.append(depth)
        if token.text in _OPENERS:
            depth += 1
    return depths


def _header(tokens: list, pairs: dict[int, int], start: int) -> tuple[str, ...]:
    """Token texts from a top-level ``method`` keyword to its first clause or its body."""
    texts = []
    index = start
    while index < len(tokens):
        text = tokens[index].text
        is_attribute = text == "{" and index + 1 < len(tokens) and tokens[index + 1].text == ":"
        if text in _CLAUSES or (text == "{" and not is_attribute):
            break
        end = pairs.get(index, index)
        texts.extend(token.text for token in tokens[index:end + 1])
        index = end + 1
    return tuple(texts)


def _textual_problems(program: str, signature: str) -> list[str]:
    """The signature and method-count checks, on tokens (comments and spacing ignored)."""
    try:
        tokens = _tokenize(program)
        pairs = _matching_delimiters(tokens)
    except SpecificationError:
        return [UNBALANCED_FEEDBACK]
    try:
        wanted = tuple(token.text for token in _tokenize(signature.strip()))
    except SpecificationError:
        wanted = ()
    depths = _depths(tokens)
    methods = [
        index for index, token in enumerate(tokens)
        if token.text == "method" and depths[index] == 0
    ]
    if not methods:
        return [NO_METHOD_FEEDBACK]
    problems = []
    if len(methods) > 1:
        problems.append(_many_methods_feedback(len(methods)))

    def matches(index: int) -> bool:
        modified = index > 0 and depths[index - 1] == 0 and tokens[index - 1].text in _MODIFIERS
        return not modified and _header(tokens, pairs, index) == wanted

    if not wanted or not any(matches(index) for index in methods):
        problems.append(_signature_feedback(signature))
    return problems


def _shape(program: str, signature: str) -> tuple[list[str], FrozenSpecification | None, str | None]:
    problems = _textual_problems(program, signature)
    if problems:
        return problems, None, None
    try:
        frozen = freeze_specification(program)  # runs `dafny resolve`
    except SpecificationError as exc:  # may hold temporary paths: record only
        return [LAYOUT_FEEDBACK], None, str(exc)
    return [], frozen, None


def check_translation_shape(program: str, signature: str) -> list[str]:
    """Model-safe problems with the program's shape; an empty list means the shape is fine.

    Checks, in order: the required signature on a single top-level method (on tokens), then
    the 05.1 layout by trying ``freeze_specification``, which runs Dafny. A layout failure
    gives a fixed message; the raw ``SpecificationError`` text is available only through
    ``check_translation``.
    """
    return _shape(program, signature)[0]


@dataclass(frozen=True)
class TranslationCheck:
    """The pre-verification checks of one translation, in the plan's order.

    ``frozen`` is kept for reuse (vacuity probe, later Prover and Corrector runs), so the
    program is never frozen twice. ``specification_error`` is the raw freeze error for the
    record; it can contain temporary paths and is never shown to the model.
    """

    problems: tuple[str, ...]  # model-safe
    integrity: IntegrityCheck
    frozen: FrozenSpecification | None
    specification_error: str | None = None

    @property
    def ok(self) -> bool:
        return not self.problems and self.frozen is not None

    @property
    def feedback(self) -> str:
        """The problems as one model-safe text for the next attempt."""
        return truncate_utf8("\n".join(self.problems), FEEDBACK_MAX_BYTES)


def check_translation(program: str, signature: str) -> TranslationCheck:
    """Integrity, then signature and method count, then ``freeze_specification``.

    Stops at the first stage that finds a problem, so pure-Python rejections never start
    Dafny. When ``ok``, the caller runs ``evaluate_candidate(program, frozen_contract=None)``
    and, after a verified result, ``check_contract_vacuity(check.frozen, program)``.
    """
    integrity = check_integrity(program)
    if not integrity.ok:
        message = f"{INTEGRITY_FEEDBACK}: " + "; ".join(integrity.violations) + "."
        return TranslationCheck((message,), integrity, None)
    problems, frozen, error = _shape(program, signature)
    return TranslationCheck(tuple(problems), integrity, frozen, error)
