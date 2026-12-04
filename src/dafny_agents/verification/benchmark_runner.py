"""Evaluate the repository's benchmark manifest with the Dafny verifier."""

import json
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from math import isfinite
from pathlib import Path

from .diagnostics import VerificationOutcome, VerificationStatus, verify_file_structured


_EXPECTED_STATUSES = {
    "pass": VerificationStatus.VERIFIED,
    "fail": VerificationStatus.VERIFICATION_FAILED,
}


@dataclass(frozen=True)
class BenchmarkResult:
    benchmark_id: str
    variant_id: str
    implementation: str
    expected_verification: str
    outcome: VerificationOutcome

    @property
    def matched(self) -> bool:
        return self.outcome.status == _EXPECTED_STATUSES[self.expected_verification]


def run_benchmarks(
    repository_root: Path, *, benchmark_id: str | None = None, timeout: float = 60
) -> list[BenchmarkResult]:
    """Run all variants or just the variants of a selected benchmark ID."""
    if not isfinite(timeout) or timeout <= 0:
        raise ValueError("The timeout must be a finite, positive number of seconds.")

    manifest_path = repository_root / "evaluation/benchmark_manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    selected = [
        benchmark
        for benchmark in manifest["benchmarks"]
        if benchmark_id is None or benchmark["id"] == benchmark_id
    ]
    if not selected:
        if benchmark_id is not None:
            raise ValueError(f"Unknown benchmark ID: {benchmark_id}")
        raise ValueError("The benchmark manifest has no benchmarks.")

    results = []
    for benchmark in selected:
        for variant in benchmark["variants"]:
            implementation = variant["implementation"]
            expected = variant["expected_verification"]
            if expected not in _EXPECTED_STATUSES:
                raise ValueError(f"Invalid verification expectation for {implementation}: {expected}")
            source = Path(implementation)
            outcome = verify_file_structured(repository_root / source, timeout=timeout)
            results.append(
                BenchmarkResult(benchmark["id"], source.stem, implementation, expected, outcome)
            )
    if not results:
        raise ValueError("The selected benchmarks contain no variants.")
    return results


def summarize_results(results: Sequence[BenchmarkResult]) -> dict[str, int | float]:
    """Count each outcome and total the elapsed times of the verification calls."""
    counts = Counter(result.outcome.status for result in results)
    errors = (
        VerificationStatus.TOOL_ERROR,
        VerificationStatus.SYNTAX_ERROR,
        VerificationStatus.RESOLUTION_ERROR,
    )
    return {
        "total_variants": len(results),
        "verified": counts[VerificationStatus.VERIFIED],
        "verification_failed": counts[VerificationStatus.VERIFICATION_FAILED],
        "tool_syntax_resolution_errors": sum(counts[status] for status in errors),
        "timeouts": counts[VerificationStatus.TIMEOUT],
        "unknown": counts[VerificationStatus.UNKNOWN],
        "matched_expected": sum(result.matched for result in results),
        "total_verification_seconds": sum(result.outcome.raw.elapsed_seconds for result in results),
    }


def write_json_report(results: Sequence[BenchmarkResult], destination: Path) -> None:
    """Write the report to a new file, leaving any existing file intact."""
    rows = [
        {
            "benchmark_id": result.benchmark_id,
            "variant_id": result.variant_id,
            "implementation": result.implementation,
            "expected_verification": result.expected_verification,
            "observed_status": result.outcome.status,
            "matched": result.matched,
            "elapsed_seconds": result.outcome.raw.elapsed_seconds,
            "timeout_origin": result.outcome.timeout_origin,
            "verified_count": result.outcome.verified_count,
            "error_count": result.outcome.error_count,
            "diagnostics": [asdict(item) for item in result.outcome.diagnostics],
            "raw": asdict(result.outcome.raw),
        }
        for result in results
    ]
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("x", encoding="utf-8") as stream:
        json.dump({"summary": summarize_results(results), "results": rows}, stream, indent=2)
        stream.write("\n")
