"""Compare formal verification and fuzzing on the same Dafny sources."""

from collections import Counter
from dataclasses import asdict
from pathlib import Path
from time import perf_counter

from .._benchmark_manifest import load_benchmarks
from .._dafny_process import check_timeout
from ..fuzzing.benchmark_runner import FuzzingConfig, _run_selected, fuzzing_report
from ..fuzzing.fuzzer import FuzzingStatus
from ..fuzzing.input_generator import GeneratedInputs
from ..verification.dafny_runner import VerificationResult
from ..verification.diagnostics import VerificationOutcome, VerificationStatus, verify_file_structured


_EXPECTED_FUZZING = {
    "correct": FuzzingStatus.PASSED,
    "incomplete_proof": FuzzingStatus.PASSED,
    "implementation_bug": FuzzingStatus.INCORRECT_OUTPUT,
}


def evaluate_benchmarks(
    root: Path, *, benchmark_id: str | None = None, config: FuzzingConfig = FuzzingConfig(),
    verification_timeout: float = 60, replay: dict[str, GeneratedInputs] | None = None,
) -> dict:
    """Run both approaches, then compare their results with the manifest expectations."""
    started = perf_counter()
    check_timeout(verification_timeout)
    benchmarks = load_benchmarks(root, benchmark_id)
    run = _run_selected(root, benchmarks, config, replay)
    report = fuzzing_report(run)
    report["configuration"]["verification_timeout"] = verification_timeout
    variants = [variant for benchmark in benchmarks for variant in benchmark["variants"]]

    for row, variant in zip(report["results"], variants, strict=True):
        verification = _verify_variant(root / row["implementation"], verification_timeout)
        row["verification"] = asdict(verification)
        row["classification"] = variant.get("classification")
        row["expected_verification"] = variant.get("expected_verification")
        row["expected_fuzzing"] = _EXPECTED_FUZZING.get(row["classification"])
        row["manual_review"] = (
            verification.status is VerificationStatus.VERIFIED
            and row["fuzzing"] is not None and row["fuzzing_status"] is not FuzzingStatus.PASSED
        )

    report["summary"].update(_verification_summary(report["results"]))
    report["summary"]["tool_errors"] += report["summary"]["verification_tool_errors"]
    report["summary"]["timeouts"] += report["summary"]["verification_timeouts"]
    report["bug_detection"] = _bug_detection(report["results"])
    report["elapsed_seconds"] = perf_counter() - started
    return report


def _verify_variant(source: Path, timeout: float) -> VerificationOutcome:
    started = perf_counter()
    try:
        return verify_file_structured(source, timeout=timeout)
    except Exception as exc:
        raw = VerificationResult(None, perf_counter() - started, error=f"{type(exc).__name__}: {exc}")
        return VerificationOutcome(VerificationStatus.TOOL_ERROR, raw, (), None, None)


def _verification_summary(rows: list[dict]) -> dict[str, int | float]:
    counts = Counter(row["verification"]["status"] for row in rows)
    return {
        "verified": counts[VerificationStatus.VERIFIED],
        "verification_failed": counts[VerificationStatus.VERIFICATION_FAILED],
        "verification_tool_errors": counts[VerificationStatus.TOOL_ERROR],
        "verification_input_errors": counts[VerificationStatus.SYNTAX_ERROR] + counts[VerificationStatus.RESOLUTION_ERROR],
        "verification_timeouts": counts[VerificationStatus.TIMEOUT],
        "verification_unknown": counts[VerificationStatus.UNKNOWN],
        "incomplete_proofs_failed_verification_passed_fuzzing": sum(
            row["classification"] == "incomplete_proof"
            and row["verification"]["status"] is VerificationStatus.VERIFICATION_FAILED
            and row["fuzzing_status"] is FuzzingStatus.PASSED for row in rows
        ),
        "manual_review": sum(row["manual_review"] for row in rows),
        "total_verification_seconds": sum(row["verification"]["raw"]["elapsed_seconds"] for row in rows),
    }


def _bug_detection(rows: list[dict]) -> dict:
    buggy = [row for row in rows if row["classification"] == "implementation_bug"]
    fuzzing = {"detected": 0, "missed": 0, "unevaluated": [], "incomplete_runs": []}
    verification = {"detected": 0, "missed": 0, "unevaluated": []}
    for row in buggy:
        implementation = row["implementation"]
        outcome = row["fuzzing"]
        if outcome is not None and outcome["incorrect_outputs"]:
            fuzzing["detected"] += 1
        elif row["fuzzing_status"] is FuzzingStatus.PASSED:
            fuzzing["missed"] += 1
        else:
            fuzzing["unevaluated"].append(implementation)

        if outcome is not None and (
            outcome["error"] or outcome["planned_tests"] == 0
            or outcome["passed_tests"] + outcome["incorrect_outputs"] < outcome["planned_tests"]
        ):
            fuzzing["incomplete_runs"].append(implementation)

        status = row["verification"]["status"]
        if status is VerificationStatus.VERIFICATION_FAILED:
            verification["detected"] += 1
        elif status is VerificationStatus.VERIFIED:
            verification["missed"] += 1
        else:
            verification["unevaluated"].append(implementation)

    for approach in (fuzzing, verification):
        approach["eligible"] = len(buggy)
        approach["detection_rate"] = approach["detected"] / len(buggy) if buggy else None
    return {"fuzzing": fuzzing, "verification": verification}
