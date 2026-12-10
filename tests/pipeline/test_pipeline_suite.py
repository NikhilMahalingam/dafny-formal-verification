"""The evaluation harness (06.5): variant mapping, diagnosis scoring, holdout inputs, approvals, table."""

import importlib.util
import json
import sys
from pathlib import Path

import pytest
from pipeline_testkit import (  # noqa: F401  (no_dafny is an autouse fixture)
    BUGGY,
    CONTRACT,
    FIXED,
    PROVED,
    WRONG,
    Stubs,
    corrector_reply,
    no_dafny,
    program,
    prover_reply,
    translator_reply,
)

from dafny_agents.agents.candidate import CandidateVerdict
from dafny_agents.agents.schemas import Diagnosis
from dafny_agents.evaluation.contract_adequacy import AdequacyVerdict
from dafny_agents.fuzzing.input_generator import GeneratedInputs, InputConfig
from dafny_agents.llm.testing import FakeProvider
from dafny_agents.llm.types import TokenUsage
from dafny_agents.pipeline import PipelineConfig, PipelineResult, PipelineStatus

RUN_SUITE = Path(__file__).resolve().parents[2] / "evaluation" / "agents" / "run_suite.py"


def _load():
    name = "dafny_agents_run_suite"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, RUN_SUITE)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


suite = _load()
INCOMPLETE = program("r := x; // the proof is missing")
REQUIREMENTS = "Return x.\n"
SIGNATURE_TEXT = "method Copy(x: int) returns (r: int)\n"
VERDICTS = {FIXED: CandidateVerdict.VERIFIED, PROVED: CandidateVerdict.VERIFIED,
            BUGGY: CandidateVerdict.VERIFICATION_FAILED, INCOMPLETE: CandidateVerdict.VERIFICATION_FAILED}


def make_tree(root: Path, *, benchmark: str = "max_integer", directory: str = "max_integer",
              separator: str = "/") -> Path:
    folder = root.joinpath(*directory.split("/"))
    folder.mkdir(parents=True)
    files = {"requirements.md": REQUIREMENTS, "signature.dfy": SIGNATURE_TEXT, "verified.dfy": FIXED,
             "buggy.dfy": BUGGY, "incomplete.dfy": INCOMPLETE}
    for name, text in files.items():
        (folder / name).write_text(text, encoding="utf-8")
    base = separator.join(directory.split("/"))
    manifest = {"evaluation_notes": "evaluation/notes.md", "benchmarks": [{
        "id": benchmark, "requirements": f"{base}{separator}requirements.md", "input_constraints": "x",
        "oracle": "unused", "variants": [
            {"implementation": f"{base}{separator}verified.dfy", "expected_verification": "pass",
             "classification": "correct"},
            {"implementation": f"{base}{separator}buggy.dfy", "expected_verification": "fail",
             "classification": "implementation_bug"},
            {"implementation": f"{base}{separator}incomplete.dfy", "expected_verification": "fail",
             "classification": "incomplete_proof"},
        ]}]}
    (root / "evaluation").mkdir(exist_ok=True)
    (root / "evaluation" / "benchmark_manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    return root


def approve(root: Path) -> None:
    path = root / "evaluation" / "agents" / "reviewed_contracts.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps([{"sha256": CONTRACT.sha256, "reviewer": "Reviewer",
                                 "timestamp": "2026-12-10T00:00:00+00:00", "how": "reviewed_contracts"}]),
                    encoding="utf-8")


class Adequacy:
    def __init__(self, verdict=AdequacyVerdict.ADEQUATE):
        self.verdict = verdict
        self.calls = []

    def __call__(self, reference, candidate, *, buggy_source=None):
        self.calls.append((reference, candidate, buggy_source))
        return type("Report", (), {"verdict": self.verdict})()


def script(execute: bool) -> list[str]:
    """translate, verified (no call), buggy, incomplete: in the order of the manifest."""
    buggy = [corrector_reply(FIXED)] if execute else [prover_reply(BUGGY, "The code looks wrong."),
                                                      corrector_reply(FIXED)]
    return [translator_reply(FIXED), *buggy, prover_reply(PROVED)]


def evaluate(root, output, *, execute=False, replies=None, adequacy=None, stubs=None, **options):
    stubs = stubs or Stubs(VERDICTS, fuzz={BUGGY: WRONG})
    provider = FakeProvider(script(execute) if replies is None else replies)
    report = suite.run_suite(root, output, provider=provider,
                             config=PipelineConfig(allow_execution=execute, fuzz_random_count=5),
                             tools=stubs.tools(), adequacy=adequacy or Adequacy(), echo=lambda text: None,
                             **options)
    return report, provider, stubs


# -- the manifest and the units ---------------------------------------------------------------------


def test_manifest_paths_accept_windows_separators(tmp_path):
    make_tree(tmp_path, directory="private dir/max", separator="\\")
    (benchmark,) = suite.load_manifest(tmp_path)
    assert benchmark.requirements == tmp_path / "private dir" / "max" / "requirements.md"
    assert benchmark.signature == tmp_path / "private dir" / "max" / "signature.dfy"
    assert [item.label for item in benchmark.variants] == ["verified", "buggy", "incomplete"]
    assert benchmark.reference.label == "verified" and benchmark.buggy.label == "buggy"


@pytest.mark.parametrize("text", ["../outside.dfy", "C:\\bench\\x.dfy", ""])
def test_manifest_paths_stay_inside_the_root(tmp_path, text):
    with pytest.raises(ValueError):
        suite.manifest_path(tmp_path, text)


def test_units_map_variants_to_modes(tmp_path):
    benchmarks = suite.load_manifest(make_tree(tmp_path))
    units = suite.select_units(benchmarks, "all")
    assert [(unit.mode, unit.label) for unit in units] == [
        ("translate", "translate"), ("repair", "verified"), ("repair", "buggy"), ("repair", "incomplete")]
    assert [unit.mode for unit in suite.select_units(benchmarks, "translate")] == ["translate"]
    assert [unit.label for unit in suite.select_units(benchmarks, "repair")] == ["verified", "buggy",
                                                                                 "incomplete"]
    assert len(suite.select_units(benchmarks, "max_integer")) == 4
    with pytest.raises(ValueError, match="unknown"):
        suite.select_units(benchmarks, "nope")


def test_each_unit_runs_in_its_mode_from_public_inputs(tmp_path):
    root = make_tree(tmp_path / "root")
    report, provider, stubs = evaluate(root, tmp_path / "out")
    assert [(row["mode"], row["label"]) for row in report.rows] == [
        ("translate", "translate"), ("repair", "verified"), ("repair", "buggy"), ("repair", "incomplete")]
    runs = [json.loads((tmp_path / "out" / row["run_dir"] / "run.json").read_text(encoding="utf-8"))
            for row in report.rows]
    assert [run["mode"] for run in runs] == ["translate", "repair", "repair", "repair"]
    assert [run["inputs"]["candidate_text"] for run in runs] == [None, FIXED, BUGGY, INCOMPLETE]
    assert all(run["inputs"]["oracle_id"] == "max_integer" for run in runs)
    assert [row["run_id"] for row in report.rows] == ["001", "002", "003", "004"]
    assert provider.remaining == 0
    assert "Return x." in provider.requests[0].messages[-1].content  # translate saw the requirements


# -- scoring ----------------------------------------------------------------------------------------


def result(status=PipelineStatus.VERIFIED_UNTESTED, diagnosis=None, calls=2):
    return PipelineResult(status, FIXED, CONTRACT, calls, TokenUsage(0, 0), Path("run"), model_calls=calls,
                          diagnosis=diagnosis)


@pytest.mark.parametrize(("classification", "outcome", "expected"), [
    ("implementation_bug", result(diagnosis=Diagnosis.IMPLEMENTATION_BUG), "correct"),
    ("incomplete_proof", result(diagnosis=Diagnosis.MISSING_PROOF_ANNOTATION), "correct"),
    ("implementation_bug", result(diagnosis=Diagnosis.MISSING_PROOF_ANNOTATION), "wrong"),
    ("incomplete_proof", result(diagnosis=Diagnosis.IMPLEMENTATION_BUG), "wrong"),
    ("implementation_bug", result(diagnosis=Diagnosis.BOTH), "partially correct"),
    ("incomplete_proof", result(diagnosis=Diagnosis.BOTH), "partially correct"),
    ("implementation_bug", result(diagnosis=Diagnosis.CONTRACT_SUSPECT), "wrong"),
    ("incomplete_proof", result(), "not diagnosed (Prover solved)"),
    ("incomplete_proof", result(PipelineStatus.BUDGET_EXHAUSTED), "not diagnosed"),
    ("implementation_bug", result(calls=0), "not diagnosed (no model call)"),
    ("correct", result(diagnosis=Diagnosis.IMPLEMENTATION_BUG), "not scored"),
    (None, result(), "not scored"),
])
def test_diagnosis_scoring(classification, outcome, expected):
    assert suite.score_diagnosis(classification, outcome) == expected


def test_rows_and_table_report_scores_and_coverage(tmp_path):
    root = make_tree(tmp_path / "root")
    adequacy = Adequacy(AdequacyVerdict.INADEQUATE)
    report, _, _ = evaluate(root, tmp_path / "out", adequacy=adequacy)
    rows = {row["label"]: row for row in report.rows}
    assert rows["translate"]["adequacy"] == "inadequate (unproven)"
    assert adequacy.calls == [(FIXED, FIXED, BUGGY)]  # reference and buggy bodies, evaluator-only
    assert rows["verified"]["model_calls"] == 0 and rows["verified"]["control"]
    assert rows["verified"]["diagnosis_score"] == "not scored"
    assert rows["buggy"]["diagnosis_score"] == "correct" and rows["buggy"]["prover_calls"] == 1
    assert rows["incomplete"]["diagnosis_score"] == "not diagnosed (Prover solved)"
    assert rows["incomplete"]["fingerprint_unchanged"] is True
    assert rows["buggy"]["fingerprint_unchanged"] is False
    assert all(row["holdout"] is None for row in report.rows)
    table = (tmp_path / "out" / "table.md").read_text(encoding="utf-8")
    assert table == report.table
    lines = {line.split(" | ")[1]: line for line in table.splitlines() if line.startswith("| max_integer")}
    assert "| 1/0/0 | 1/1 |" in lines["buggy"]
    assert "| 0/0/0 (1 not diagnosed (Prover solved)) | 0/1 |" in lines["incomplete"]
    assert "inadequate (unproven) 1" in lines["translate"]
    assert "not run" in lines["buggy"]  # no holdout without --execute
    assert ("Prover calls spent on buggy inputs: 1 over 1 runs "
            "(the cost of running without execution)") in table
    assert "neither follows from `verified`" in table


def test_repetitions_and_variability(tmp_path):
    root = make_tree(tmp_path / "root")
    one = script(False)  # each unit runs its repetitions back to back
    replies = [one[0]] * 2 + one[1:3] * 2 + [one[3]] * 2
    report, provider, _ = evaluate(root, tmp_path / "out", replies=replies, repetitions=2)
    assert len(report.rows) == 8 and provider.remaining == 0
    assert [row["repetition"] for row in report.rows][:2] == [1, 2]
    assert len(set(row["run_dir"] for row in report.rows)) == 8


# -- approvals --------------------------------------------------------------------------------------


def test_missing_reviewed_contracts_means_unreviewed(tmp_path):
    root = make_tree(tmp_path / "root")
    messages = []
    stubs = Stubs(VERDICTS)
    report = suite.run_suite(root, tmp_path / "out", provider=FakeProvider(script(False)),
                             tools=stubs.tools(), adequacy=Adequacy(), echo=messages.append)
    assert report.reviewed_contracts is None
    verified = [row for row in report.rows if row["verified"]]
    assert len(verified) == 4
    assert {row["status"] for row in verified} == {"VERIFIED_UNREVIEWED_CONTRACT"}
    assert not any(row["contract_reviewed"] for row in report.rows)
    assert "reviewed_contracts.json is missing" in report.table
    assert any("every contract is unreviewed" in message for message in messages)
    settings = json.loads((tmp_path / "out" / "suite.json").read_text(encoding="utf-8"))
    assert settings["reviewed_contracts"] is None and settings["approvals"] == 0


def test_reviewed_contracts_become_approvals(tmp_path):
    root = make_tree(tmp_path / "root")
    approve(root)
    report, _, _ = evaluate(root, tmp_path / "out")
    assert {row["status"] for row in report.rows} == {"VERIFIED_UNTESTED"}
    assert all(row["contract_reviewed"] for row in report.rows)
    run = tmp_path / "out" / report.rows[2]["run_dir"]
    lines = (run / "approvals.jsonl").read_text(encoding="utf-8").splitlines()
    approvals = [json.loads(line) for line in lines]
    assert approvals[0]["how"] == "reviewed_contracts" and approvals[0]["reviewer"] == "Reviewer"


# -- holdout inputs ---------------------------------------------------------------------------------


@pytest.mark.parametrize("benchmark", ["max_integer", "array_max", "linear_search"])
def test_holdout_excludes_in_loop_cases_and_repeats(benchmark):
    from dafny_agents.fuzzing.input_generator import generate_inputs

    cases, removed = suite.holdout_cases(benchmark, seed=suite.HOLDOUT_SEED, in_loop_count=100,
                                         in_loop_seed=42)
    keys = [suite.canonical_case(case) for case in cases]
    in_loop = generate_inputs(benchmark, random_count=100, seed=42)
    assert len(keys) == len(set(keys)) == suite.HOLDOUT_COUNT - removed
    assert not set(keys) & {suite.canonical_case(case) for case in in_loop.edge_cases + in_loop.random_cases}


def test_holdout_removes_overlap_and_duplicates(monkeypatch):
    def fake_generate(benchmark_id, *, random_count, seed, include_edge_cases=True, **_):
        config = InputConfig(benchmark_id, random_count, seed, (-100, 100), 50, include_edge_cases)
        if include_edge_cases:  # the in-loop set
            return GeneratedInputs(config, ((1, 2),), ((3, 4),))
        return GeneratedInputs(config, (), ((1, 2), (5, 6), [5, 6], (3, 4), (7, 8)))

    monkeypatch.setattr(suite, "generate_inputs", fake_generate)
    cases, removed = suite.holdout_cases("max_integer", seed=1, in_loop_count=1, in_loop_seed=2, count=5)
    assert cases == [[5, 6], [7, 8]] and removed == 3


def test_holdout_runs_after_the_run_on_the_final_program(tmp_path):
    root = make_tree(tmp_path / "root")
    approve(root)
    holdout_calls = []

    def holdout_fuzz(path, benchmark_id, *, test_inputs):
        holdout_calls.append((path.read_text(encoding="utf-8"), benchmark_id, list(test_inputs)))
        return WRONG if path.read_text(encoding="utf-8") == PROVED else stubs.fuzz_program(path, benchmark_id)

    stubs = Stubs(VERDICTS, fuzz={BUGGY: WRONG})
    report, _, _ = evaluate(root, tmp_path / "out", execute=True, stubs=stubs, holdout_fuzz=holdout_fuzz,
                            holdout_seed=7)
    record = json.loads((tmp_path / "out" / "holdout" / "max_integer.json").read_text(encoding="utf-8"))
    assert record["seed"] == 7 and record["include_edge_cases"] is False
    assert record["in_loop"] == {"random_count": 5, "seed": 42}
    assert [call[0] for call in holdout_calls] == [FIXED, FIXED, FIXED, PROVED]  # final programs only
    assert all(call[2] == record["cases"] for call in holdout_calls)
    assert holdout_calls[0][2] and not any(call[0] in (BUGGY, INCOMPLETE) for call in holdout_calls)
    rows = {row["label"]: row for row in report.rows}
    assert rows["buggy"]["status"] == "VERIFIED_AND_TESTED" and rows["buggy"]["holdout"]["passed"]
    assert rows["incomplete"]["holdout"]["passed"] is False  # in-loop passed, the holdout did not
    lines = {line.split(" | ")[1]: line for line in report.table.splitlines() if line.startswith("| max_")}
    assert "| 1/1 | 1/1 | 1/1 |" in lines["buggy"] and "| 1/1 | 1/1 | 0/1 |" in lines["incomplete"]
    # nothing about the holdout reaches a run record
    for path in (tmp_path / "out" / "runs").rglob("*"):
        if path.is_file():
            assert '"holdout' not in path.read_text(encoding="utf-8")


def test_holdout_needs_a_strict_pass(tmp_path):
    from pipeline_testkit import fuzz_result

    from dafny_agents.fuzzing.fuzzer import FuzzingStatus

    summary = suite.run_holdout(FIXED, "max_integer", [[1, 2]],
                                lambda path, benchmark_id, test_inputs: fuzz_result(FuzzingStatus.PASSED,
                                                                                    planned=0))
    assert summary["passed"] is False


# -- the output directory and replay ----------------------------------------------------------------


def test_the_output_directory_is_never_reused(tmp_path):
    root = make_tree(tmp_path / "root")
    (tmp_path / "out").mkdir()
    with pytest.raises(FileExistsError):
        evaluate(root, tmp_path / "out", replies=[])


def test_replay_checks_every_run_without_model_calls(tmp_path, capsys):
    root = make_tree(tmp_path / "root")
    evaluate(root, tmp_path / "out")
    checked = suite.replay_suite(tmp_path / "out")
    assert [problem for _, problem in checked] == [None] * 4
    assert suite.main(["--replay", str(tmp_path / "out")]) == 0
    assert "Replayed 4 runs; 0 failed." in capsys.readouterr().out
