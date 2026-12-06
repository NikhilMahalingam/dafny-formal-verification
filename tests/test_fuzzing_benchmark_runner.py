import json
import runpy
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock

import pytest

from dafny_agents._dafny_process import ProcessResult
from dafny_agents.fuzzing import CompilationResult, CompilationStatus, FuzzingResult, FuzzingStatus
from dafny_agents.fuzzing import benchmark_runner as runner
from dafny_agents.fuzzing.benchmark_runner import FuzzingConfig


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def version_probe(monkeypatch):
    monkeypatch.setattr(runner, "run_dafny", Mock(return_value=ProcessResult(0, 0.1, stdout="4.11.0\n")))


def _passed(path, benchmark_id, *, test_inputs, **timeouts):
    return FuzzingResult(
        benchmark_id=benchmark_id, status=FuzzingStatus.PASSED, elapsed_seconds=0.25,
        planned_tests=len(test_inputs), attempted_tests=len(test_inputs), passed_tests=len(test_inputs),
    )


def test_json_round_trip_reuses_one_batch_per_benchmark(monkeypatch, tmp_path):
    generate = Mock(wraps=runner.generate_inputs)
    fuzz = Mock(side_effect=_passed)
    monkeypatch.setattr(runner, "generate_inputs", generate)
    monkeypatch.setattr(runner, "fuzz_program", fuzz)
    config = FuzzingConfig(random_count=4, seed=92, compilation_timeout=20, execution_timeout=3)

    run = runner.run_fuzz_benchmarks(ROOT, benchmark_id="linear_search", config=config)
    generate.assert_called_once_with("linear_search", random_count=4, seed=92, include_edge_cases=True)
    assert [call.args[0].stem for call in fuzz.call_args_list] == ["verified", "buggy", "incomplete"]
    assert fuzz.call_count == 3
    cases = fuzz.call_args_list[0].kwargs["test_inputs"]
    for call in fuzz.call_args_list:
        assert call.kwargs == dict(test_inputs=cases, compilation_timeout=20, execution_timeout=3)

    path = tmp_path / "report.json"
    runner.write_report(runner.fuzzing_report(run), path)
    report = json.loads(path.read_text(encoding="utf-8"))
    assert report["inputs"]["linear_search"]["config"]["random_count"] == 4
    assert report["dafny_version"] == "4.11.0" and report["python_version"]
    assert report["summary"]["fuzzing_passed"] == 3
    for row in report["results"]:
        assert row["source_sha256"] == sha256((ROOT / row["implementation"]).read_bytes()).hexdigest()
        assert "classification" not in row

    replay, recorded = runner.load_replay(path)
    assert replay == run.inputs and config == FuzzingConfig(**recorded)
    repeated = runner.run_fuzz_benchmarks(ROOT, benchmark_id="linear_search", config=config, replay=replay)
    assert repeated.replayed_inputs and repeated.inputs == run.inputs
    assert fuzz.call_args.kwargs["test_inputs"] == cases
    generate.assert_called_once()
    with pytest.raises(ValueError, match="Replay report has no inputs"):
        runner.run_fuzz_benchmarks(ROOT, benchmark_id="max_integer", config=config, replay=replay)


def test_runner_isolates_compilation_timeout_and_unexpected_errors(monkeypatch):
    def outcomes(path, benchmark_id, *, test_inputs, **timeouts):
        if path.name == "buggy.dfy":
            raise RuntimeError("unexpected evaluator error")
        if path.name == "verified.dfy":
            return FuzzingResult(
                benchmark_id=benchmark_id, status=FuzzingStatus.COMPILATION_FAILED, elapsed_seconds=1,
                compilation=CompilationResult(None, 1, status=CompilationStatus.TIMEOUT, timed_out=True),
                planned_tests=len(test_inputs), unexecuted_tests=len(test_inputs),
                invalid_or_unevaluated_tests=len(test_inputs),
            )
        return _passed(path, benchmark_id, test_inputs=test_inputs, **timeouts)

    monkeypatch.setattr(runner, "fuzz_program", outcomes)
    run = runner.run_fuzz_benchmarks(ROOT, benchmark_id="array_max", config=FuzzingConfig(random_count=1))
    first, failed, final = run.results
    assert first.fuzzing.compilation.timed_out
    assert failed.fuzzing.error == "RuntimeError: unexpected evaluator error"
    assert final.fuzzing.status is FuzzingStatus.PASSED
    summary = runner.summarize_fuzzing(run.results)
    assert summary["compilation_timeouts"] == summary["timeouts"] == 1
    assert summary["evaluation_errors"] == 1
    assert summary["compilation_errors"] == summary["behavioral_failures"] == 0


def test_fuzzing_cli_replays_report_and_preserves_existing_output(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(runner, "fuzz_program", _passed)
    main = runpy.run_path(str(ROOT / "scripts/fuzz_benchmarks.py"))["main"]
    report = tmp_path / "fuzzing.json"
    replay = tmp_path / "replay.json"
    assert main([
        "--benchmark", "max_integer", "--no-edge-cases", "--random-count", "2", "--seed", "8",
        "--execution-timeout", "5", "--json-output", str(report),
    ]) == 0
    assert main([
        "--benchmark", "max_integer", "--replay-inputs", str(report), "--json-output", str(replay),
    ]) == 0
    assert "Fuzzing passed: 2" in capsys.readouterr().out
    first = json.loads(report.read_text(encoding="utf-8"))
    second = json.loads(replay.read_text(encoding="utf-8"))
    assert second["replayed_inputs"]
    assert first["inputs"] == second["inputs"] and first["configuration"] == second["configuration"]

    with pytest.raises(SystemExit) as error:
        main(["--json-output", str(report)])
    assert error.value.code == 2
    assert json.loads(report.read_text(encoding="utf-8")) == first


def test_empty_batch_reports_evaluation_errors_for_all_variants():
    config = FuzzingConfig(random_count=0, include_edge_cases=False)
    run = runner.run_fuzz_benchmarks(ROOT, benchmark_id="max_integer", config=config)
    assert all(row.fuzzing.status is FuzzingStatus.EVALUATION_ERROR for row in run.results)
    assert all(row.fuzzing.compilation is None for row in run.results)
    summary = runner.summarize_fuzzing(run.results)
    assert summary["evaluation_errors"] == 2
    assert summary["fuzzing_passed"] == summary["behavioral_failures"] == 0


def test_malformed_replay_report_is_rejected(tmp_path):
    report = tmp_path / "invalid.json"
    report.write_text('{"schema_version": 1, "inputs": [], "configuration": {}}', encoding="utf-8")
    with pytest.raises(ValueError, match="inputs and configuration objects"):
        runner.load_replay(report)
