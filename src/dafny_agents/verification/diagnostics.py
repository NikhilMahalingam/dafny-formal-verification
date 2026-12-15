"""Read the JSON lines produced by Dafny 4.11."""

import json
import re
from dataclasses import dataclass
from enum import StrEnum
from os import PathLike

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
    source: str
    line: int | None


@dataclass(frozen=True)
class VerificationOutcome:
    status: VerificationStatus
    raw: VerificationResult
    diagnostics: tuple[Diagnostic, ...] = ()


SUMMARY = re.compile(r"Dafny program verifier finished with \d+ verified, (\d+) errors?")
TOOL_FAILURE = re.compile(r"^(internal (error|exception)|unhandled exception|fatal error|prover error|Z3 not found)\b",
                          re.IGNORECASE | re.MULTILINE)


def parse_output(output):
    messages = []
    statuses = []
    for line in output.splitlines():
        if not line.strip():
            continue
        record = json.loads(line)
        value = record["value"]
        if record["type"] == "status":
            statuses.append(value.strip())
            continue
        if record["type"] != "diagnostic" or value["severity"] not in (1, 2, 3, 4):
            raise ValueError("Unknown Dafny record")

        message = value["defaultFormatMessage"]
        #Dafny treats a missing loop or forall body as a warning. Never accept it as a proof.
        if value["severity"] != 1 and "has no body" not in message:
            continue
        for i, arg in enumerate(value.get("arguments") or []):
            message = message.replace("{" + str(i) + "}", str(arg))
        start = value.get("location", {}).get("range", {}).get("start", {})
        messages.append(Diagnostic(message, value["source"], start.get("line")))
    return tuple(messages), statuses


def classify_result(raw: VerificationResult) -> VerificationOutcome:
    code = raw.exit_code
    output = raw.stdout + "\n" + raw.stderr
    if raw.timed_out:
        return VerificationOutcome(VerificationStatus.TIMEOUT, raw)
    if raw.error or code not in (0, 2, 4) or TOOL_FAILURE.search(output):
        return VerificationOutcome(VerificationStatus.TOOL_ERROR, raw)
    try:
        messages, statuses = parse_output(output)
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return VerificationOutcome(VerificationStatus.UNKNOWN, raw)

    sources = {d.source for d in messages}
    summaries = [match for s in statuses if (match := SUMMARY.fullmatch(s))]
    errors = summaries[0][1] if len(summaries) == 1 else None
    status = VerificationStatus.UNKNOWN
    if sources & {"Project", "Compiler"}:
        status = VerificationStatus.TOOL_ERROR
    elif any("has no body" in d.message for d in messages):
        status = VerificationStatus.RESOLUTION_ERROR
    elif code == 2 and sources == {"Parser"}:
        status = VerificationStatus.SYNTAX_ERROR
    elif code == 2 and sources == {"Resolver"}:
        status = VerificationStatus.RESOLUTION_ERROR
    elif code == 4:
        if any("timed out after" in d.message for d in messages) or any("time out" in s for s in statuses):
            status = VerificationStatus.TIMEOUT
        elif errors not in (None, "0") and sources == {"Verifier"}:
            status = VerificationStatus.VERIFICATION_FAILED
    elif code == 0 and errors == "0" and len(statuses) == 1 and not messages:
        status = VerificationStatus.VERIFIED
    return VerificationOutcome(status, raw, messages)


def verify_file_structured(path: str | PathLike[str], *, timeout: float = 60) -> VerificationOutcome:
    return classify_result(verify_file(path, timeout=timeout, json_output=True))
