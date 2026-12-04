"""Classify Dafny's JSON diagnostics without interpreting the source code."""

import json
import re
from dataclasses import dataclass
from enum import StrEnum
from os import PathLike
from typing import Literal

from .dafny_runner import VerificationResult, verify_file


class VerificationStatus(StrEnum):
    VERIFIED = "VERIFIED"
    VERIFICATION_FAILED = "VERIFICATION_FAILED"
    SYNTAX_ERROR = "SYNTAX_ERROR"
    RESOLUTION_ERROR = "RESOLUTION_ERROR"
    TIMEOUT = "TIMEOUT"
    TOOL_ERROR = "TOOL_ERROR"
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class Diagnostic:
    message: str
    category: str
    source: str | None
    filename: str | None
    line: int | None
    column: int | None


@dataclass(frozen=True)
class VerificationOutcome:
    status: VerificationStatus
    raw: VerificationResult
    diagnostics: tuple[Diagnostic, ...]
    verified_count: int | None
    error_count: int | None
    timeout_origin: Literal["subprocess", "dafny"] | None = None


_SUMMARY = re.compile(
    r"Dafny program verifier finished with ([0-9]{1,10}) verified, ([0-9]{1,10}) errors?(.*)"
)
_TIMEOUTS = re.compile(r", [1-9]\d* time outs?(?:,|$)")
_SOLVER_TIMEOUT = re.compile(r"^Verification of .+ timed out after \d", re.IGNORECASE)
_TOOL_FAILURE = re.compile(
    r"^(?:internal (?:error|exception)|unhandled exception|fatal error|prover error|Z3 not found)\b",
    re.IGNORECASE | re.MULTILINE,
)
_CATEGORIES = {
    "postcondition": "postcondition",
    "invariant could not be proved on entry": "invariant_initialization",
    "maintained by the loop": "invariant_maintenance",
    "assertion might not hold": "assertion",
    "index out of range": "bounds",
    "decreases clause": "termination",
    "precondition": "precondition",
}


def _as_object(value: object) -> dict[str, object]:
    return value if isinstance(value, dict) else {}


def _as_text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _position(value: object, minimum: int) -> int | None:
    return value if type(value) is int and value >= minimum else None


def _diagnostic(value: dict[str, object]) -> Diagnostic | None:
    message = _as_text(value.get("defaultFormatMessage"))
    if message is None:
        return None
    arguments = value.get("arguments")
    if isinstance(arguments, list) and arguments:
        replacements = {f"{{{i}}}": str(arg) for i, arg in enumerate(arguments)}
        message = re.sub(
            r"\{\d+\}", lambda match: replacements.get(match[0], match[0]), message
        )

    source = _as_text(value.get("source"))
    location = _as_object(value.get("location"))
    filename = _as_text(location.get("filename"))
    category = {
        "Parser": "syntax", "Resolver": "resolution",
        "Project": "tool", "Compiler": "tool",
    }.get(source, "unknown")
    if source == "Verifier":
        if filename is None and _TOOL_FAILURE.match(message):
            category = "tool"
        elif _SOLVER_TIMEOUT.match(message):
            category = "timeout"
        else:
            normalized = message.lower()
            category = next(
                (kind for fragment, kind in _CATEGORIES.items() if fragment in normalized),
                "verification",
            )

    start = _as_object(_as_object(location.get("range")).get("start"))
    return Diagnostic(
        message=message,
        category=category,
        source=source,
        filename=filename,
        line=_position(start.get("line"), 1),
        column=_position(start.get("character"), 0),
    )


def _parse_output(output: str) -> tuple[list[Diagnostic], list[str], bool]:
    diagnostics = []
    statuses = []
    malformed = False
    for line in output.split("\n"):
        if not line.strip():
            continue
        try:
            record = _as_object(json.loads(line))
        except (ValueError, RecursionError):
            malformed = True
            continue

        value = record.get("value")
        if record.get("type") == "status" and isinstance(value, str):
            statuses.append(value.strip())
            continue
        if record.get("type") == "diagnostic" and isinstance(value, dict):
            severity = value.get("severity")
            if type(severity) is int and severity in (2, 3, 4):
                continue
            if type(severity) is int and severity == 1:
                diagnostic = _diagnostic(value)
            else:
                diagnostic = None
            if diagnostic is not None:
                diagnostics.append(diagnostic)
                continue
        malformed = True
    return diagnostics, statuses, malformed


def classify_result(raw: VerificationResult) -> VerificationOutcome:
    """Classify results collected from Dafny with `--json-output`."""
    output = raw.stdout + "\n" + raw.stderr
    diagnostics, statuses, malformed = _parse_output(output)
    sources = {item.source for item in diagnostics}
    categories = {item.category for item in diagnostics}
    summaries = [match for text in statuses if (match := _SUMMARY.fullmatch(text))]
    verified_count = None
    error_count = len(diagnostics) or None
    summary_suffix = None
    if len(summaries) == 1:
        summary = summaries[0]
        verified_count, error_count = int(summary[1]), int(summary[2])
        summary_suffix = summary[3]

    code = raw.exit_code
    status = VerificationStatus.UNKNOWN
    timeout_origin: Literal["subprocess", "dafny"] | None = None
    if raw.timed_out:
        status = VerificationStatus.TIMEOUT
        timeout_origin = "subprocess"
    elif (
        raw.error is not None
        or code in (1, 3)
        or (code is not None and (code < 0 or code >= 0x80000000))
        or "tool" in categories
        or _TOOL_FAILURE.search(output)
    ):
        status = VerificationStatus.TOOL_ERROR
    elif code == 2 and not malformed:
        if sources == {"Parser"}:
            status = VerificationStatus.SYNTAX_ERROR
        elif sources == {"Resolver"}:
            status = VerificationStatus.RESOLUTION_ERROR
    elif code == 4:
        if "timeout" in categories or (summary_suffix is not None and _TIMEOUTS.search(summary_suffix)):
            status = VerificationStatus.TIMEOUT
            timeout_origin = "dafny"
        elif summary_suffix == "" and error_count and sources == {"Verifier"} and not malformed:
            status = VerificationStatus.VERIFICATION_FAILED
    elif (
        code == 0 and summary_suffix == "" and error_count == 0
        and len(statuses) == 1 and not sources and not malformed
    ):
        status = VerificationStatus.VERIFIED

    return VerificationOutcome(
        status, raw, tuple(diagnostics), verified_count, error_count, timeout_origin
    )


def verify_file_structured(
    path: str | PathLike[str], *, timeout: float = 60
) -> VerificationOutcome:
    """Verify any Dafny source file and preserve its raw results in the outcome."""
    return classify_result(verify_file(path, timeout=timeout, json_output=True))
