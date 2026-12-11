"""Per-implementation verification results from Dafny's CSV log (``--log-format csv``).

The file summary (``N verified``) counts every implementation in the file, so it cannot
tell whether one particular method was checked. Dafny 4.11's CSV log has one row per
implementation and kind, for example ``ArrayMax (correctness),Passed,...``. A method
with an empty body has no ``correctness`` row at all.
"""

import csv
import io
import json
from dataclasses import dataclass
from os import PathLike
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from .._dafny_process import check_dafny_source, run_dafny
from .dafny_runner import VerificationResult
from .diagnostics import VerificationOutcome, classify_result

CORRECTNESS = "correctness"
WELL_FORMEDNESS = "well-formedness"
PASSED = "Passed"

_NAME_COLUMN = "TestResult.DisplayName"
_OUTCOME_COLUMN = "TestResult.Outcome"
_RESULTS_FILE = "Results File:"


class MethodLogError(ValueError):
    """Dafny's CSV verification log could not be read."""


@dataclass(frozen=True)
class MethodResult:
    """One row of the log: an implementation, the kind of check and Dafny's outcome."""

    name: str  # e.g. "ArrayMax"
    kind: str  # "correctness" | "well-formedness" (other text is kept as Dafny wrote it)
    outcome: str  # "Passed" | "Failed" | as Dafny wrote it

    @property
    def passed(self) -> bool:
        return self.outcome == PASSED


@dataclass(frozen=True)
class MethodLogOutcome:
    """The structured outcome of the run plus its per-implementation rows.

    ``methods`` is None when Dafny wrote no readable log (for example after a parse error,
    a timeout or a tool failure), and an empty tuple when the log had no rows.
    """

    outcome: VerificationOutcome
    methods: tuple[MethodResult, ...] | None

    def method_verified(self, name: str) -> bool | None:
        """True when ``name`` has a passed correctness row and no failed row.

        False when it has no correctness row or any of its rows failed; None when the
        log is unavailable. A well-formedness row alone does not count: it checks the
        contract, not the body.
        """
        if self.methods is None:
            return None
        rows = [row for row in self.methods if row.name == name]
        return any(row.kind == CORRECTNESS for row in rows) and all(row.passed for row in rows)


def parse_method_log(text: str) -> tuple[MethodResult, ...]:
    """Parse the CSV text Dafny 4.11 writes for ``--log-format csv``.

    Raises ``MethodLogError`` when the header lacks the name or outcome column or a
    display name is not ``<name> (<kind>)``.
    """
    reader = csv.DictReader(io.StringIO(text.removeprefix("\ufeff")))
    fields = reader.fieldnames or []
    if _NAME_COLUMN not in fields or _OUTCOME_COLUMN not in fields:
        raise MethodLogError("The verification log has no display-name or outcome column")
    results = []
    try:
        for row in reader:
            display = (row.get(_NAME_COLUMN) or "").strip()
            outcome = (row.get(_OUTCOME_COLUMN) or "").strip()
            name, separator, kind = display.rpartition(" (")
            if not separator or not name or not kind.endswith(")") or not outcome:
                raise MethodLogError(f"Unexpected verification log row: {display!r}")
            results.append(MethodResult(name, kind[:-1], outcome))
    except csv.Error as exc:
        raise MethodLogError(f"Malformed verification log: {exc}") from exc
    return tuple(results)


def _is_results_file_status(line: str) -> bool:
    try:
        record = json.loads(line)
    except (ValueError, RecursionError):
        return False
    value = record.get("value") if isinstance(record, dict) else None
    return (
        isinstance(record, dict) and record.get("type") == "status"
        and isinstance(value, str) and value.strip().startswith(_RESULTS_FILE)
    )


def strip_results_file_status(stdout: str) -> str:
    """Drop the ``Results File: <path>`` status record that the CSV logger adds.

    ``classify_result`` accepts exactly one status record for a verified run, and the
    record also holds a temporary path.
    """
    return "\n".join(line for line in stdout.split("\n") if not _is_results_file_status(line))


def verify_with_method_log(path: str | PathLike[str], *, timeout: float = 60) -> MethodLogOutcome:
    """Verify a Dafny file like ``verify_file_structured``, plus Dafny's per-method log.

    The outcome's ``raw`` result has the ``Results File`` status record removed; that
    record would otherwise make every verified run classify as UNKNOWN.
    """
    started = perf_counter()
    try:
        source = check_dafny_source(path, timeout)
    except ValueError as exc:
        raw = VerificationResult(None, perf_counter() - started, error=str(exc))
        return MethodLogOutcome(classify_result(raw), None)

    with TemporaryDirectory(prefix="dafny-method-log-") as directory:
        log = Path(directory) / "log.csv"
        arguments = [
            "verify", "--json-output", "--log-format", f"csv;LogFileName={log}", str(source),
        ]
        result = run_dafny(arguments, timeout=timeout)
        raw = VerificationResult(
            result.exit_code, result.elapsed_seconds, strip_results_file_status(result.stdout),
            result.stderr, result.timed_out, result.error,
        )
        methods = None
        try:
            methods = parse_method_log(log.read_text(encoding="utf-8-sig"))
        except (OSError, UnicodeError, MethodLogError):
            pass
    return MethodLogOutcome(classify_result(raw), methods)
