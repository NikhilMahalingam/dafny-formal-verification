import json
from pathlib import Path

import pytest

from dafny_agents._dafny_process import ProcessResult
from dafny_agents.evaluation import benchmark_evaluator as evaluator
from dafny_agents.evaluation.metrics import bug_detection, verification_summary
from dafny_agents.fuzzing import (
    CompilationResult, CompilationStatus, ExecutionResult, ExecutionStatus, FailureCategory,
    FuzzFailure, FuzzingResult, FuzzingStatus,
)
from dafny_agents.fuzzing import benchmark_runner as runner
from dafny_agents.verification import VerificationStatus
from dafny_agents.verification.dafny_runner import VerificationResult
from dafny_agents.verification.diagnostics import Diagnostic, VerificationOutcome


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def version_probe(monkeypatch):
    monkeypatch.setattr(runner, "run_dafny", lambda *args, **kwargs: ProcessResult(0, 0.1, stdout="4.11.0"))


def test_metrics_keep_faults_and_unavailable_measurements_separate(monkeypatch):
    def fuzz(path, benchmark_id, *, test_inputs, **timeouts):
        planned = len(test_inputs)
        if path.stem == "buggy" and benchmark_id == "max_integer":
            return FuzzingResult(
                benchmark_id=benchmark_id, status=FuzzingStatus.COMPILATION_FAILED, elapsed_seconds=0.5,
                compilation=CompilationResult(2, 0.5, status=CompilationStatus.COMPILATION_FAILED),
                planned_tests=planned, unexecuted_tests=planned, invalid_or_unevaluated_tests=planned,
            )
        if path.stem == "buggy" and benchmark_id == "array_max":
            execution = ExecutionResult(None, 0.5, status=ExecutionStatus.TIMEOUT, timed_out=True)
            failure = FuzzFailure(case_index=0, arguments=test_inputs[0], category=FailureCategory.TIMEOUT,
                                  execution=execution)
            return FuzzingResult(
                benchmark_id=benchmark_id, status=FuzzingStatus.TIMEOUT, elapsed_seconds=0.5,
                planned_tests=planned, attempted_tests=planned, timeouts=1, passed_tests=planned - 1,
                failures=(failure,),
            )
        if path.stem == "buggy":
            execution = ExecutionResult(0, 0.1, status=ExecutionStatus.EXECUTED, returned_value=-1)
            failure = FuzzFailure(
                case_index=1, arguments=test_inputs[1], category=FailureCategory.INCORRECT_OUTPUT,
                expected="a matching index", execution=execution,
            )
            adapter = FuzzFailure(
                case_index=0, arguments=test_inputs[0], category=FailureCategory.ADAPTER_ERROR,
                execution=ExecutionResult(2, 0.1, status=ExecutionStatus.ADAPTER_ERROR, error="Adapter failed"),
            )
            return FuzzingResult(
                benchmark_id=benchmark_id, status=FuzzingStatus.INCORRECT_OUTPUT, elapsed_seconds=0.5,
                planned_tests=planned, attempted_tests=planned, incorrect_outputs=1, passed_tests=planned - 2,
                invalid_or_unevaluated_tests=1, failures=(adapter, failure),
            )
        return FuzzingResult(
            benchmark_id=benchmark_id, status=FuzzingStatus.PASSED, elapsed_seconds=0.5,
            planned_tests=planned, attempted_tests=planned, passed_tests=planned,
        )

    def verify(path, *, timeout):
        assert timeout == 7
        if path.parent.name == "max_integer" and path.stem == "buggy":
            raise RuntimeError("verifier unavailable")
        if path.stem == "verified" or path.parent.name == "linear_search" and path.stem == "buggy":
            return VerificationOutcome(VerificationStatus.VERIFIED, VerificationResult(0, 0.25), (), 1, 0)
        diagnostic = Diagnostic("Unproved postcondition", "postcondition", "Verifier", str(path), 3, 0)
        return VerificationOutcome(
            VerificationStatus.VERIFICATION_FAILED, VerificationResult(4, 0.25), (diagnostic,), 0, 1,
        )

    monkeypatch.setattr(runner, "fuzz_program", fuzz)
    monkeypatch.setattr(evaluator, "verify_file_structured", verify)
    report = evaluator.evaluate_benchmarks(ROOT, verification_timeout=7, config=runner.FuzzingConfig(random_count=2))
    summary = report["summary"]
    assert summary["total_variants"] == 8
    assert summary["verified"] == 4 and summary["verification_failed"] == 3
    assert summary["fuzzing_passed"] == 5 and summary["behavioral_failures"] == 1
    assert summary["compilation_errors"] == summary["execution_timeouts"] == summary["tool_errors"] == 1
    assert summary["evaluation_errors"] == 1
    assert summary["incomplete_proofs_failed_verification_passed_fuzzing"] == 2
    assert summary["total_fuzzing_seconds"] == 4
    assert summary["manual_review"] == 1

    detection = report["bug_detection"]
    assert detection["fuzzing"]["eligible"] == detection["verification"]["eligible"] == 3
    assert detection["fuzzing"]["detected"] == detection["verification"]["detected"] == 1
    assert len(detection["fuzzing"]["unevaluated"]) == 2
    assert len(detection["fuzzing"]["incomplete_runs"]) == 3
    assert len(detection["verification"]["unevaluated"]) == 1
    assert detection["fuzzing"]["detection_rate"] == pytest.approx(1 / 3)
    (conflict,) = [row for row in report["results"] if row["manual_review"]]
    assert conflict["implementation"] == "benchmarks/linear_search/buggy.dfy"
    assert conflict["classification"] == "implementation_bug"
    assert conflict["expected_verification"] == "fail"
    assert conflict["fuzzing"]["failures"][1]["actual"] == -1

    saved_rows = json.loads(json.dumps(report["results"], default=str))
    assert bug_detection(saved_rows) == detection
    assert verification_summary(saved_rows) == verification_summary(report["results"])


def test_verification_only_has_explicit_unavailable_fuzzing(monkeypatch, tmp_path):
    directory = tmp_path / "evaluation"
    directory.mkdir()
    (directory / "benchmark_manifest.json").write_text(json.dumps({"benchmarks": [
        {"id": "proof_only", "variants": [{"implementation": "proof_only.dfy"}]},
    ]}), encoding="utf-8")
    source = tmp_path / "proof_only.dfy"
    source.write_text("method ProofOnly() {}", encoding="utf-8")

    def verify(path, *, timeout):
        assert path == source
        return VerificationOutcome(VerificationStatus.VERIFIED, VerificationResult(0, 0.25), (), 1, 0)

    monkeypatch.setattr(evaluator, "verify_file_structured", verify)
    report = evaluator.evaluate_benchmarks(tmp_path)
    (row,) = report["results"]
    assert row["verification"]["status"] is VerificationStatus.VERIFIED
    assert row["fuzzing_status"] == "NOT_EVALUATED" and row["fuzzing"] is None
    assert row["unavailable_reason"] and not row["manual_review"]
    assert report["summary"]["fuzzing_not_evaluated"] == 1
    assert report["summary"]["fuzzing_passed"] == report["summary"]["behavioral_failures"] == 0
    assert report["inputs"] == {}
