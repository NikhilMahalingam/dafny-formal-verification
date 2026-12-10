import json
import runpy
from pathlib import Path
from unittest.mock import patch

import pytest

from dafny_agents.verification import (
    Diagnostic,
    VerificationOutcome,
    VerificationResult,
    VerificationStatus,
)
from dafny_agents.verification.benchmark_runner import (
    run_benchmarks,
    summarize_results,
    write_json_report,
)


ROOT = Path(__file__).resolve().parents[1]


def _outcome(status: VerificationStatus) -> VerificationOutcome:
    codes = {VerificationStatus.VERIFIED: 0, VerificationStatus.VERIFICATION_FAILED: 4}
    diagnostics = ()
    if status == VerificationStatus.VERIFICATION_FAILED:
        diagnostics = (
            Diagnostic("a postcondition could not be proved", "postcondition",
                       "Verifier", "buggy.dfy", 5, 0),
        )
    return VerificationOutcome(
        status, VerificationResult(codes.get(status), 0.25, stdout="raw output"),
        diagnostics, None, None,
    )


def _mock_verification(path: Path, *, timeout: float) -> VerificationOutcome:
    status = (
        VerificationStatus.VERIFIED if path.stem == "verified"
        else VerificationStatus.VERIFICATION_FAILED
    )
    return _outcome(status)


def test_existing_manifest_evaluates_all_variants_without_changing_sources():
    sources = {
        path: path.read_bytes()
        for path in (ROOT / "benchmarks").rglob("*")
        if path.suffix in (".dfy", ".md")
    }
    with patch(
        "dafny_agents.verification.benchmark_runner.verify_file_structured",
        side_effect=_mock_verification,
    ) as verify:
        results = run_benchmarks(ROOT)

    assert verify.call_count == 8
    assert {call.args[0] for call in verify.call_args_list} == {
        path for path in sources if path.suffix == ".dfy" and path.name != "signature.dfy"
    }
    assert summarize_results(results) == {
        "total_variants": 8,
        "verified": 3,
        "verification_failed": 5,
        "tool_syntax_resolution_errors": 0,
        "timeouts": 0,
        "unknown": 0,
        "matched_expected": 8,
        "total_verification_seconds": 2.0,
    }
    assert all(path.read_bytes() == content for path, content in sources.items())


@pytest.mark.parametrize(
    ("status", "summary_key"),
    [
        (VerificationStatus.SYNTAX_ERROR, "tool_syntax_resolution_errors"),
        (VerificationStatus.RESOLUTION_ERROR, "tool_syntax_resolution_errors"),
        (VerificationStatus.TOOL_ERROR, "tool_syntax_resolution_errors"),
        (VerificationStatus.TIMEOUT, "timeouts"),
        (VerificationStatus.UNKNOWN, "unknown"),
        (VerificationStatus.VERIFIED, "verified"),
    ],
)
def test_expected_failure_only_matches_a_proof_failure(status, summary_key):
    with patch(
        "dafny_agents.verification.benchmark_runner.verify_file_structured",
        return_value=_outcome(status),
    ) as verify:
        results = run_benchmarks(ROOT, benchmark_id="max_integer", timeout=2.5)

    assert {call.kwargs["timeout"] for call in verify.call_args_list} == {2.5}
    assert {result.benchmark_id for result in results} == {"max_integer"}
    assert {result.variant_id for result in results} == {"verified", "buggy"}
    assert not any(result.matched for result in results if result.expected_verification == "fail")
    assert summarize_results(results)[summary_key] == 2


def test_missing_source_and_missing_dafny_are_distinct_mismatches(tmp_path):
    manifest_path = tmp_path / "evaluation/benchmark_manifest.json"
    manifest_path.parent.mkdir()
    manifest = {
        "benchmarks": [{
            "id": "example",
            "variants": [
                {"implementation": "missing.dfy", "expected_verification": "fail"},
                {"implementation": "available.dfy", "expected_verification": "fail"},
            ],
        }]
    }
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    (tmp_path / "available.dfy").touch()

    with patch("subprocess.Popen", side_effect=FileNotFoundError) as run:
        missing, unavailable = run_benchmarks(tmp_path)

    run.assert_called_once()
    assert missing.outcome.raw.error and "missing.dfy" in missing.outcome.raw.error
    assert unavailable.outcome.raw.error and "not found on PATH" in unavailable.outcome.raw.error
    for result in (missing, unavailable):
        assert result.outcome.status == VerificationStatus.TOOL_ERROR
        assert not result.matched


def test_cli_selects_benchmark_and_exports_json(tmp_path, capsys):
    main = runpy.run_path(str(ROOT / "scripts/verify_benchmarks.py"))["main"]
    report_path = tmp_path / "reports/results.json"

    with patch(
        "dafny_agents.verification.benchmark_runner.verify_file_structured",
        side_effect=_mock_verification,
    ):
        code = main(["--benchmark", "max_integer", "--json-output", str(report_path)])

    assert code == 0
    assert "Matched expected outcomes: 2/2" in capsys.readouterr().out
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert report["summary"]["total_variants"] == 2
    rows = {row["variant_id"]: row for row in report["results"]}
    assert set(rows) == {"verified", "buggy"}
    buggy = rows["buggy"]
    assert buggy["expected_verification"] == "fail"
    assert buggy["observed_status"] == "VERIFICATION_FAILED"
    assert buggy["matched"] is True
    assert buggy["elapsed_seconds"] == 0.25
    assert buggy["diagnostics"][0]["category"] == "postcondition"
    assert buggy["raw"]["stdout"] == "raw output"
    assert "classification" not in buggy


def test_cli_returns_nonzero_when_an_expected_success_fails(capsys):
    main = runpy.run_path(str(ROOT / "scripts/verify_benchmarks.py"))["main"]
    with patch(
        "dafny_agents.verification.benchmark_runner.verify_file_structured",
        return_value=_outcome(VerificationStatus.VERIFICATION_FAILED),
    ):
        code = main(["--benchmark", "max_integer"])

    assert code == 1
    assert "Matched expected outcomes: 1/2" in capsys.readouterr().out


def test_json_export_refuses_to_overwrite_a_source_file(tmp_path):
    source = tmp_path / "example.dfy"
    source.write_text("method Example() {}", encoding="utf-8")

    with pytest.raises(FileExistsError):
        write_json_report([], source)

    assert source.read_text(encoding="utf-8") == "method Example() {}"


def test_unknown_benchmark_id_is_rejected():
    with pytest.raises(ValueError, match="Unknown benchmark ID"):
        run_benchmarks(ROOT, benchmark_id="missing")


def test_timeout_does_not_prevent_later_variants(tmp_path):
    timeout = VerificationOutcome(
        VerificationStatus.TIMEOUT, VerificationResult(None, 0.25, timed_out=True),
        (), None, None, timeout_origin="subprocess",
    )
    with patch(
        "dafny_agents.verification.benchmark_runner.verify_file_structured",
        side_effect=[timeout, _outcome(VerificationStatus.VERIFICATION_FAILED)],
    ):
        results = run_benchmarks(ROOT, benchmark_id="max_integer")

    assert [result.matched for result in results] == [False, True]
    path = tmp_path / "results.json"
    write_json_report(results, path)
    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["summary"]["timeouts"] == 1
    assert report["results"][0]["timeout_origin"] == "subprocess"
