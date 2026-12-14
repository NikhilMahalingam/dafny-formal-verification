"""Execution is opt-in (06.5 test 7): with ``allow_execution=False`` the fuzzer is never called."""

import pytest
from pipeline_testkit import (  # noqa: F401  (no_dafny is an autouse fixture)
    BUGGY,
    FIXED,
    PROVED,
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

from dafny_agents.agents.candidate import CandidateVerdict
from dafny_agents.llm.testing import FakeProvider
from dafny_agents.pipeline import PipelineStatus, read_steps, run_repair, run_translate

VERDICTS = {BUGGY: CandidateVerdict.VERIFICATION_FAILED, FIXED: CandidateVerdict.VERIFIED,
            PROVED: CandidateVerdict.VERIFIED, ("nocontract", FIXED): CandidateVerdict.VERIFIED}


@pytest.mark.parametrize("oracle_id", [None, "max_integer"])
def test_repair_never_fuzzes_without_permission(tmp_path, oracle_id):
    stubs = Stubs(VERDICTS, fuzz_allowed=False)
    provider = FakeProvider([prover_reply(BUGGY), corrector_reply(FIXED)])
    result = run_repair(BUGGY, provider=provider, config=config(tmp_path), oracle_id=oracle_id,
                        tools=stubs.tools())
    assert result.status is PipelineStatus.VERIFIED_UNREVIEWED_CONTRACT and not result.tested
    assert stubs.fuzzed == []
    assert "fuzz" not in [step["kind"] for step in read_steps(result.run_dir)]


def test_verified_input_never_fuzzes_without_permission(tmp_path):
    stubs = Stubs(VERDICTS, fuzz_allowed=False)
    result = run_repair(FIXED, provider=FakeProvider([]), config=config(tmp_path), oracle_id="max_integer",
                        tools=stubs.tools())
    assert result.model_calls == 0 and stubs.fuzzed == []


def test_translate_never_fuzzes_without_permission(tmp_path):
    stubs = Stubs(VERDICTS, fuzz_allowed=False)
    result = run_translate("Return x.", SIGNATURE, provider=FakeProvider([translator_reply(FIXED)]),
                           config=config(tmp_path), oracle_id="max_integer", tools=stubs.tools())
    assert result.status is PipelineStatus.VERIFIED_UNREVIEWED_CONTRACT and stubs.fuzzed == []


def test_execution_needs_a_supported_oracle(tmp_path):
    with pytest.raises(ValueError):
        run_repair(BUGGY, provider=FakeProvider([]), config=config(tmp_path, allow_execution=True),
                   tools=Stubs().tools())
    with pytest.raises(ValueError):
        run_repair(BUGGY, provider=FakeProvider([]), config=config(tmp_path), oracle_id="unknown",
                   tools=Stubs().tools())
    assert not (tmp_path / "runs").exists()  # rejected before a run directory is made


def test_fuzzing_reads_the_exact_current_source(tmp_path):
    stubs = Stubs(VERDICTS, fuzz={BUGGY: WRONG})
    run_repair(BUGGY, provider=FakeProvider([corrector_reply(FIXED)]),
               config=config(tmp_path, allow_execution=True), oracle_id="max_integer", tools=stubs.tools())
    assert stubs.fuzzed == [BUGGY, FIXED]


@pytest.mark.parametrize("verdict", [
    CandidateVerdict.INTEGRITY_VIOLATION, CandidateVerdict.CONTRACT_CHANGED,
    CandidateVerdict.EXECUTABLE_CHANGED, CandidateVerdict.CONTRACT_CHECK_UNAVAILABLE,
])
def test_a_rejected_proposal_is_never_fuzzed(tmp_path, verdict):
    # Plan 06.5: only safeguard-cleared code is compiled (compile_file uses --no-verify, no sandbox).
    stubs = Stubs({**VERDICTS, WEAKENED: verdict}, fuzz={BUGGY: WRONG})
    provider = FakeProvider([corrector_reply(WEAKENED), corrector_reply(FIXED)])
    run_repair(BUGGY, provider=provider, config=config(tmp_path, allow_execution=True),
               oracle_id="max_integer", tools=stubs.tools())
    assert WEAKENED not in stubs.fuzzed
    assert stubs.fuzzed == [BUGGY, FIXED]

