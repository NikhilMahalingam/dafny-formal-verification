"""Run records (06.5 test 6): completeness, create-new writes, no key, replay without model calls."""

import json
import subprocess
from datetime import UTC, datetime

import pytest
from pipeline_testkit import (  # noqa: F401  (no_dafny is an autouse fixture)
    BUGGY,
    CONTRACT,
    FIXED,
    SIGNATURE,
    WEAKENED,
    WRONG,
    Stubs,
    config,
    corrector_reply,
    no_dafny,
    prover_reply,
    translator_reply,
)

from dafny_agents._dafny_process import ProcessResult
from dafny_agents.agents.candidate import CandidateVerdict
from dafny_agents.llm.config import LLMSettings
from dafny_agents.llm.errors import ProviderUnavailable
from dafny_agents.llm.testing import FakeProvider
from dafny_agents.llm.transcript import read_records
from dafny_agents.pipeline import (
    Budget,
    ContractApproval,
    PipelineStatus,
    RunRecorder,
    read_steps,
    replay,
    run_repair,
    run_translate,
)
from dafny_agents.pipeline import records
from dafny_agents.pipeline.records import text_sha256

SENTINEL = "sk-SENTINEL-do-not-write-0123456789"
APPROVED = (ContractApproval(CONTRACT.sha256, "tester", "2026-12-10T00:00:00+00:00", "approvals_file"),)


def busy_run(tmp_path, run_id="abc123"):
    """Prover (malformed), Corrector (rejected), retry after unavailability, Corrector (fixed), fuzzing."""
    stubs = Stubs({WEAKENED: CandidateVerdict.CONTRACT_CHANGED, FIXED: CandidateVerdict.VERIFIED},
                  fuzz={BUGGY: WRONG})
    provider = FakeProvider([corrector_reply(WEAKENED), ProviderUnavailable("down"), corrector_reply(FIXED)],
                            settings=LLMSettings(model="fake-model", api_key_env="LLM_API_KEY"))
    result = run_repair(BUGGY, provider=provider, oracle_id="max_integer", tools=stubs.tools(), run_id=run_id,
                        config=config(tmp_path, allow_execution=True, approvals=APPROVED))
    return result, provider


def test_every_step_and_call_is_recorded(tmp_path):
    result, provider = busy_run(tmp_path)
    assert result.status is PipelineStatus.VERIFIED_AND_TESTED
    steps = read_steps(result.run_dir)
    assert [step["kind"] for step in steps] == ["input", "fuzz", "correct", "correct", "fuzz"]
    assert [step["index"] for step in steps] == [1, 2, 3, 4, 5]
    calls = read_records(result.run_dir / "calls.jsonl")
    assert len(calls) == len(provider.requests) == result.model_calls == 3
    assert sum(len(step["calls"]) for step in steps) == 3
    assert [call.error["type"] if call.error else None for call in calls] == [None,
                                                                              "ProviderUnavailable", None]
    assert sorted(path.name for path in (result.run_dir / "candidates").iterdir()) == ["001.dfy", "002.dfy"]
    assert (result.run_dir / "final.dfy").read_text(encoding="utf-8") == FIXED
    corrector = steps[3]
    assert corrector["adopted"] and corrector["diagnosis"] == "implementation_bug"
    assert corrector["prompt_version"].startswith("corrector-")
    assert corrector["candidate_sha256"] == text_sha256(FIXED)


def test_run_json_holds_inputs_settings_and_totals(tmp_path):
    result, _ = busy_run(tmp_path)
    run = json.loads((result.run_dir / "run.json").read_text(encoding="utf-8"))
    assert run["status"] == "VERIFIED_AND_TESTED" and run["mode"] == "repair"
    assert run["inputs"]["source_sha256"] == text_sha256(BUGGY) and run["inputs"]["candidate_text"] == BUGGY
    assert run["git_commit"] == "c" * 40 and run["dafny_version"] == "4.11.0"
    assert run["llm"]["api_key_env"] == "LLM_API_KEY" and run["llm"]["model"] == "fake-model"
    assert run["budget"]["max_model_calls"] == Budget().max_model_calls
    assert run["settings"]["allow_execution"] is True and run["contract_reviewed"] is True
    assert run["frozen_contract"]["sha256"] == CONTRACT.sha256 and run["tested"] is True
    assert run["totals"]["model_calls"] == 3 and run["totals"]["attempts"]["corrector"] == 2
    assert run["diagnosis"] == "implementation_bug"
    assert result.run_dir.name == "20261210T120000Z-abc123" and ":" not in result.run_dir.name


def test_the_api_key_sentinel_is_absent(tmp_path, monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", SENTINEL)
    result, _ = busy_run(tmp_path)
    for path in result.run_dir.rglob("*"):
        if path.is_file():
            assert SENTINEL not in path.read_text(encoding="utf-8", errors="replace"), path


def test_a_run_directory_is_never_reused(tmp_path):
    first, _ = busy_run(tmp_path)
    before = {path: path.read_bytes() for path in first.run_dir.rglob("*") if path.is_file()}
    with pytest.raises(FileExistsError):
        busy_run(tmp_path)  # same clock, same run id
    assert {path: path.read_bytes() for path in first.run_dir.rglob("*") if path.is_file()} == before


def test_record_writers_never_overwrite(tmp_path):
    recorder = RunRecorder(tmp_path, datetime(2026, 1, 1, tzinfo=UTC), "x1")
    recorder.write_final("a")
    with pytest.raises(FileExistsError):
        recorder.write_final("b")
    recorder.write_run({"status": None})
    with pytest.raises(FileExistsError):
        recorder.write_run({"status": None})
    (recorder.run_dir / "candidates" / "002.dfy").write_text("someone else", encoding="utf-8")
    assert recorder.write_candidate("one") == "candidates/001.dfy"
    with pytest.raises(FileExistsError):
        recorder.write_candidate("two")
    with pytest.raises(ValueError):
        RunRecorder(tmp_path, datetime(2026, 1, 1, tzinfo=UTC), "../escape")


def test_replay_needs_no_model_calls(tmp_path):
    result, provider = busy_run(tmp_path)
    calls_before = len(provider.requests)
    replayed = replay(result.run_dir)
    assert len(provider.requests) == calls_before
    assert replayed.status == "VERIFIED_AND_TESTED"
    assert replayed.final_source == result.final_source == FIXED
    assert replayed.model_calls == result.model_calls
    assert replayed.adopted == ("candidates/002.dfy",)


def test_replay_of_a_translate_run(tmp_path):
    stubs = Stubs({("nocontract", BUGGY): CandidateVerdict.VERIFICATION_FAILED,
                   FIXED: CandidateVerdict.VERIFIED})
    provider = FakeProvider([translator_reply(BUGGY), prover_reply(FIXED)])
    result = run_translate("Return x.", SIGNATURE, provider=provider, config=config(tmp_path),
                           tools=stubs.tools())
    replayed = replay(result.run_dir)
    assert replayed.adopted == ("candidates/001.dfy", "candidates/002.dfy")
    assert replayed.final_source == FIXED


def test_replay_of_a_rejected_input(tmp_path):
    stubs = Stubs({BUGGY: CandidateVerdict.INTEGRITY_VIOLATION})
    result = run_repair(BUGGY, provider=FakeProvider([]), config=config(tmp_path), tools=stubs.tools())
    assert result.final_source is None and not (result.run_dir / "final.dfy").exists()
    assert replay(result.run_dir).status == "INPUT_REJECTED"


def test_replay_detects_a_changed_candidate(tmp_path):
    result, _ = busy_run(tmp_path)
    path = result.run_dir / "candidates" / "002.dfy"
    path.write_text(path.read_text(encoding="utf-8") + "// edited\n", encoding="utf-8")
    with pytest.raises(ValueError):
        replay(result.run_dir)


def test_git_commit_and_dafny_version_fail_soft(monkeypatch):
    def broken(*args, **kwargs):
        raise OSError("no git")

    monkeypatch.setattr(subprocess, "run", broken)
    assert records.git_commit() is None
    monkeypatch.setattr(records, "run_dafny", lambda *a, **k: ProcessResult(1, 0.0, stdout="", stderr="boom"))
    assert records.dafny_version() is None
    monkeypatch.setattr(records, "run_dafny", lambda *a, **k: ProcessResult(0, 0.0, stdout="4.11.0\n"))
    assert records.dafny_version() == "4.11.0"
    monkeypatch.setattr(records, "run_dafny", broken)
    assert records.dafny_version() is None
