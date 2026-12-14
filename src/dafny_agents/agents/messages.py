"""Agent inputs: what a model may see, with paths and ground truth kept out."""

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ..verification.diagnostics import VerificationOutcome

if TYPE_CHECKING:  # Phase B supplies the type; never imported at run time here.
    from ..safeguards.specification import FrozenSpecification

CANDIDATE_NAME = "candidate.dfy"
PROPOSAL_MAX_BYTES = 4096  # as in the repair study
FEEDBACK_MAX_BYTES = 2500  # as in the repair study
MESSAGE_MAX_BYTES = 1000
SOURCE_LINE_MAX_BYTES = 200
TRUNCATION_MARKER = "\n[Truncated for context length.]"

_STOP = r"""\s"'<>|*?,;()\[\]{}"""
_EXTENSIONS = "dfy|md|json|jsonl|py|txt|csv|toml|ya?ml|log|bpl|smt2|cs|dll|exe"
_FILE = rf"[^{_STOP}:/\\]*\.(?:{_EXTENSIONS})\b"
_NOT_AFTER_CODE = r"(?<![\w.)\]])"  # `x/y`, `a[i]/n` and `f(x)/2` are division, not paths
_PATH = re.compile(
    "|".join((
        # Windows drive or extended-length path. Spaces are allowed up to a `.dfy` name.
        r"(?:\\\\\?\\)?(?<![A-Za-z])[A-Za-z]:[\\/](?:[^\r\n\"'<>|*?]*?\.dfy\b|[^\s\"'<>|*?]*)",
        # UNC path: \\server\share\...
        rf"\\\\[^{_STOP}\\]+(?:\\[^{_STOP}\\]*)+",
        # The private roots, even without a file name: benchmarks/<id>, evaluation\
        rf"(?<![\w-])(?:benchmarks|evaluation)[/\\][^{_STOP}:]*",
        # POSIX absolute or home path with at least two components, or ending in a file name.
        rf"{_NOT_AFTER_CODE}~?/[^{_STOP}:/\\]+/[^{_STOP}:]*|{_NOT_AFTER_CODE}~?/{_FILE}",
        # Relative path that ends in a known file name: benchmarks/x/buggy.dfy, ..\x\y.md
        rf"(?<![\w.)\]-])(?:[^{_STOP}:/\\]+[/\\])+{_FILE}",
        # Bare Dafny or Markdown file name.
        rf"(?<![\w.-])[\w.-]+\.(?:dfy|md)\b",
    ))
)


def scrub_paths(text: str) -> str:
    """Replace every path or file name in ``text`` with ``candidate.dfy``.

    Pure string matching, so Windows and POSIX paths are handled the same on
    every host. Division such as ``a/b`` is left alone.
    """
    return _PATH.sub(CANDIDATE_NAME, text)


def truncate_utf8(text: str, max_bytes: int) -> str:
    """Keep ``text`` within ``max_bytes`` UTF-8 bytes, marker included."""
    encoded = text.encode()
    if len(encoded) <= max_bytes:
        return text
    marker = TRUNCATION_MARKER.encode()
    keep = max(max_bytes - len(marker), 0)
    head = encoded[:keep].decode(errors="ignore")
    return (head + TRUNCATION_MARKER) if len(marker) <= max_bytes else head


@dataclass(frozen=True)
class FuzzFailureView:
    """What an agent may see about one failing fuzz case."""

    arguments: tuple[object, ...]
    observed: object | None  # return value, or None
    outcome: str  # "wrong_result" | "runtime_error" | "timeout"
    expected_description: str  # the oracle's acceptance rule in words


@dataclass(frozen=True)
class DiagnosticView:
    """One Dafny diagnostic, located in ``candidate.dfy``. Positions are as Dafny reports them."""

    line: int | None  # 1-based
    column: int | None  # 0-based
    category: str
    message: str  # paths replaced by candidate.dfy
    source_line: str | None  # the candidate line that ``line`` points to


def diagnostics_view(outcome: VerificationOutcome, source: str) -> tuple[DiagnosticView, ...]:
    """Build model-safe views from a structured outcome; never uses raw output or file names."""
    lines = source.splitlines()
    views = []
    for diagnostic in outcome.diagnostics:
        line = diagnostic.line
        source_line = None
        if line is not None and 1 <= line <= len(lines):
            source_line = truncate_utf8(lines[line - 1].rstrip(), SOURCE_LINE_MAX_BYTES)
        views.append(DiagnosticView(
            line=line,
            column=diagnostic.column,
            category=diagnostic.category,
            message=truncate_utf8(scrub_paths(diagnostic.message), MESSAGE_MAX_BYTES),
            source_line=source_line,
        ))
    return tuple(views)


@dataclass(frozen=True)
class AttemptSummary:
    """An earlier proposal and the feedback it got, truncated as in the repair study.

    Paths in the feedback are scrubbed before truncation; the proposal is kept verbatim."""

    proposal: str | None  # None when the attempt produced no program
    feedback: str

    def __post_init__(self) -> None:
        if self.proposal is not None:
            object.__setattr__(self, "proposal", truncate_utf8(self.proposal, PROPOSAL_MAX_BYTES))
        feedback = truncate_utf8(scrub_paths(self.feedback), FEEDBACK_MAX_BYTES)  # scrub, then cut
        object.__setattr__(self, "feedback", feedback)


@dataclass(frozen=True)
class AgentInput:
    """Everything an agent may see. There is deliberately no field for the manifest,
    the classification, a reference source, a benchmark ID or any path."""

    requirements: str | None  # English requirements
    signature: str | None  # required method signature
    candidate_source: str | None  # current program, presented as candidate.dfy
    frozen_contract: "FrozenSpecification | None"
    diagnostics: tuple[DiagnosticView, ...] = ()
    fuzz_failures: tuple[FuzzFailureView, ...] = ()
    history: tuple[AttemptSummary, ...] = ()  # earlier proposals plus feedback in this run
