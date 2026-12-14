"""Shared prompt pieces in the repair study's section layout: a title line, then its body.

``PROMPT_VERSION`` convention: every agent class sets ``PROMPT_VERSION = "<agent>-<n>"``
and bumps ``n`` whenever its own prompt text changes. Changes to the shared pieces in this
module bump ``PROMPTING_VERSION`` instead. ``BaseAgent`` records both in each result as
``"<agent>-<n>+<PROMPTING_VERSION>"``.
"""

from collections.abc import Iterable

from ..safeguards.specification import FrozenSpecification
from .messages import (
    CANDIDATE_NAME,
    AttemptSummary,
    DiagnosticView,
    FuzzFailureView,
    scrub_paths,
    truncate_utf8,
)

PROMPTING_VERSION = "shared-1"

DIAGNOSTICS_LIMIT = 10
DIAGNOSTICS_MAX_BYTES = 6000
FUZZ_FAILURES_LIMIT = 3
FUZZ_VALUE_MAX_BYTES = 400
HISTORY_LIMIT = 3
HISTORY_MAX_BYTES = 3 * (4096 + 2500 + 200)

SYSTEM_PREAMBLE = """\
You write Dafny 4.11 programs that the Dafny verifier accepts.
Rules for every program you return:
- Return the complete program: a single standalone method with its contract and body.
- Do not use assume, expect or print statements.
- Do not use attributes such as {:verify false}, {:axiom} or {:extern}, and no extern code.
- Do not use decreases *, include, import, module, class or trait.
- Every method, function, predicate and loop has a body.
Reply with one json object and nothing else. It must match the json example you are given,
with exactly the same keys."""

CONTRACT_TITLE = "Frozen contract (keep every line exactly as written)"


def bounded(text: str, max_bytes: int) -> str:
    """Keep ``text`` within ``max_bytes`` UTF-8 bytes, marker included; never splits a character."""
    return truncate_utf8(text, max_bytes)


def render_sections(sections: Iterable[tuple[str, str | None]]) -> str:
    """Join titled blocks; a block whose body is None or blank is left out."""
    blocks = [
        f"{title}\n{body.rstrip()}"
        for title, body in sections
        if body is not None and body.strip()
    ]
    return "\n\n".join(blocks) + "\n"


def render_candidate(source: str) -> str:
    """The candidate program as a fenced block labelled ``candidate.dfy``."""
    return f"{CANDIDATE_NAME}\n```dafny\n{source.rstrip()}\n```"


def render_json_example(example: str) -> str:
    """The reply instruction plus a response model's ``EXAMPLE``."""
    return f"Reply with one json object shaped like this example:\n```json\n{example.strip()}\n```"


def contract_text(frozen: FrozenSpecification) -> str:
    """Helper definitions, then the method's signature with one clause per line (no body).

    Only text taken from the source itself: no digest and no separate method name."""
    header = [frozen.signature.rstrip(), *(f"  {text.rstrip()}" for _, text in frozen.clauses)]
    parts = [text.rstrip() for _, text in frozen.dependencies]
    parts.append("\n".join(header))
    return "\n\n".join(parts)


def render_contract(frozen: FrozenSpecification) -> str:
    """The frozen contract as a titled section with a fenced Dafny block."""
    return f"{CONTRACT_TITLE}\n```dafny\n{contract_text(frozen)}\n```"


def render_diagnostics(
    diagnostics: Iterable[DiagnosticView],
    *,
    limit: int = DIAGNOSTICS_LIMIT,
    max_bytes: int = DIAGNOSTICS_MAX_BYTES,
) -> str:
    """Numbered diagnostics with the pointed-to source line. Columns are shown 1-based."""
    items = list(diagnostics)
    if not items:
        return "(none)"
    entries = []
    for number, item in enumerate(items[:limit], start=1):
        where = CANDIDATE_NAME
        if item.line is not None:
            where += f" line {item.line}"
            if item.column is not None:
                where += f", column {item.column + 1}"
        entry = f"{number}. {where} [{item.category}]: {scrub_paths(item.message)}"
        if item.source_line is not None and item.line is not None:
            entry += f"\n   {item.line} | {item.source_line}"
        entries.append(entry)
    if len(items) > limit:
        entries.append(f"({len(items) - limit} more diagnostics not shown)")
    return bounded("\n".join(entries), max_bytes)


def _value(value: object) -> str:
    return bounded(repr(value), FUZZ_VALUE_MAX_BYTES)


def render_fuzz_failures(
    failures: Iterable[FuzzFailureView], *, limit: int = FUZZ_FAILURES_LIMIT
) -> str:
    """The first ``limit`` failing cases as concrete counterexamples, arguments shown exactly."""
    items = list(failures)
    if not items:
        return "(none)"
    entries = []
    for number, item in enumerate(items[:limit], start=1):
        observed = "no value" if item.observed is None else _value(item.observed)
        entries.append(
            f"{number}. arguments: {_value(item.arguments)}\n"
            f"   observed: {observed} ({item.outcome})\n"
            f"   expected: {scrub_paths(item.expected_description)}"
        )
    if len(items) > limit:
        entries.append(f"({len(items) - limit} more failing cases not shown)")
    return "\n".join(entries)


def render_history(
    history: Iterable[AttemptSummary],
    *,
    limit: int = HISTORY_LIMIT,
    max_bytes: int = HISTORY_MAX_BYTES,
) -> str:
    """Earlier attempts, oldest first. Keeps the most recent ``limit`` attempts that fit
    in ``max_bytes`` and drops older ones; numbering stays that of the whole run."""
    items = list(history)
    if not items:
        return "(none)"
    kept: list[str] = []
    used = 0
    first_kept = len(items) + 1
    for number in range(len(items), max(len(items) - limit, 0), -1):
        item = items[number - 1]
        program = "(no program)" if item.proposal is None else (
            f"```dafny\n{item.proposal.rstrip()}\n```")
        entry = f"Your proposal {number}\n{program}\nFeedback\n{scrub_paths(item.feedback).rstrip()}"
        size = len(entry.encode()) + 2
        if kept and used + size > max_bytes:
            break
        kept.insert(0, entry)
        used += size
        first_kept = number
    if first_kept > 1:
        kept.insert(0, f"({first_kept - 1} earlier attempts not shown)")
    return bounded("\n\n".join(kept), max_bytes)
