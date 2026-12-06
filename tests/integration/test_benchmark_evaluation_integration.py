import json
import shutil
from hashlib import sha256

import pytest

from dafny_agents.evaluation.benchmark_evaluator import evaluate_benchmarks
from dafny_agents.fuzzing.benchmark_runner import FuzzingConfig, load_replay, write_report


pytestmark = [
    pytest.mark.dafny_integration,
    pytest.mark.skipif(shutil.which("dafny") is None, reason="Dafny is not on PATH"),
]


def test_combined_evaluation_continues_after_errors_and_rebuilds_on_replay(tmp_path):
    sources = {
        "build_error.dfy": "method Broken( { }",
        "times_out.dfy": """method MaxInteger(a: int, b: int) returns (r: int) decreases * {
  r := a;
  while true decreases * {}
}""",
        "proof_fails.dfy": """method MaxInteger(a: int, b: int) returns (r: int)
  ensures r == a && r > b
{ if a >= b { r := a; } else { r := b; } }""",
        "proof_only.dfy": "method ProofOnly() {}",
    }
    for path, source in sources.items():
        (tmp_path / path).write_bytes(source.encode("utf-8"))
    directory = tmp_path / "evaluation"
    directory.mkdir()
    (directory / "benchmark_manifest.json").write_text(json.dumps({"benchmarks": [
        {"id": "max_integer", "oracle": "dafny_agents.oracles.check_max_integer", "variants": [
            {"implementation": path} for path in sources if path != "proof_only.dfy"
        ]},
        {"id": "proof_only", "variants": [{"implementation": "proof_only.dfy"}]},
    ]}), encoding="utf-8")
    config = FuzzingConfig(random_count=1, include_edge_cases=False, execution_timeout=2)
    report = evaluate_benchmarks(tmp_path, config=config)
    broken, slow, proof_fails, proof_only = report["results"]
    assert broken["verification"]["status"] == "SYNTAX_ERROR"
    assert broken["fuzzing_status"] == "COMPILATION_FAILED" and broken["fuzzing"]["attempted_tests"] == 0
    assert slow["fuzzing_status"] == "TIMEOUT" and slow["fuzzing"]["timeouts"] == 1
    assert proof_fails["verification"]["status"] == "VERIFICATION_FAILED"
    assert proof_fails["verification"]["diagnostics"]
    assert proof_fails["fuzzing_status"] == "PASSED" and proof_fails["fuzzing"]["passed_tests"] == 1
    assert proof_only["verification"]["status"] == "VERIFIED"
    assert proof_only["fuzzing_status"] == "NOT_EVALUATED"

    path = tmp_path / "report.json"
    write_report(report, path)
    batches, _ = load_replay(path)
    repeated = evaluate_benchmarks(tmp_path, benchmark_id="max_integer", config=config, replay=batches)
    assert repeated["replayed_inputs"] and repeated["inputs"] == report["inputs"]
    assert [row["fuzzing_status"] for row in repeated["results"]] == [
        row["fuzzing_status"] for row in report["results"][:3]
    ]
    first_build = proof_fails["fuzzing"]["compilation"]["output_directory"]
    second_build = repeated["results"][2]["fuzzing"]["compilation"]["output_directory"]
    assert first_build != second_build and not first_build.exists() and not second_build.exists()
    for row in report["results"]:
        implementation = row["implementation"]
        original = sources[implementation].encode("utf-8")
        assert (tmp_path / implementation).read_bytes() == original
        assert row["source_sha256"] == sha256(original).hexdigest()
