"""Compute metrics from combined benchmark reports, including saved JSON."""

from collections import Counter

from ..fuzzing.fuzzer import FuzzingStatus
from ..verification.diagnostics import VerificationStatus


def verification_summary(rows: list[dict]) -> dict[str, int | float]:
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
            and row["verification"]["status"] == VerificationStatus.VERIFICATION_FAILED
            and row["fuzzing_status"] == FuzzingStatus.PASSED
            for row in rows
        ),
        "manual_review": sum(row["manual_review"] for row in rows),
        "total_verification_seconds": sum(row["verification"]["raw"]["elapsed_seconds"] for row in rows),
    }


def bug_detection(rows: list[dict]) -> dict:
    """Count every injected bug in the denominator, even if a tool failed."""
    buggy = [row for row in rows if row["classification"] == "implementation_bug"]
    fuzzing = {"detected": 0, "missed": 0, "unevaluated": [], "incomplete_runs": []}
    verification = {"detected": 0, "missed": 0, "unevaluated": []}
    for row in buggy:
        implementation = row["implementation"]
        outcome = row["fuzzing"]
        if outcome is not None and outcome["incorrect_outputs"]:
            fuzzing["detected"] += 1
        elif row["fuzzing_status"] == FuzzingStatus.PASSED:
            fuzzing["missed"] += 1
        else:
            fuzzing["unevaluated"].append(implementation)

        #A counterexample still counts if a later case timed out.
        if outcome is not None and (
            outcome["error"] or outcome["planned_tests"] == 0
            or outcome["passed_tests"] + outcome["incorrect_outputs"] < outcome["planned_tests"]
        ):
            fuzzing["incomplete_runs"].append(implementation)

        status = row["verification"]["status"]
        if status == VerificationStatus.VERIFICATION_FAILED:
            verification["detected"] += 1
        elif status == VerificationStatus.VERIFIED:
            verification["missed"] += 1
        else:
            verification["unevaluated"].append(implementation)

    for approach in (fuzzing, verification):
        approach["eligible"] = len(buggy)
        approach["detection_rate"] = approach["detected"] / len(buggy) if buggy else None
    return {"fuzzing": fuzzing, "verification": verification}
