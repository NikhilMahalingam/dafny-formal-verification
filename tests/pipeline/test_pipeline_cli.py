"""``scripts/run_agents.py`` (06.5 CLI): argument handling, review flags, the key, an end-to-end repair."""

import json
import runpy
from pathlib import Path

import pytest
from pipeline_testkit import (  # noqa: F401  (no_dafny is an autouse fixture)
    BUGGY,
    CONTRACT,
    FIXED,
    WRONG,
    Stubs,
    corrector_reply,
    no_dafny,
    prover_reply,
)

import dafny_agents.llm
from dafny_agents.agents.candidate import CandidateVerdict
from dafny_agents.agents.prompting import render_contract
from dafny_agents.llm.testing import FakeProvider

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "run_agents.py"
SENTINEL = "sk-SENTINEL-cli-never-written-0123456789"
VERDICTS = {FIXED: CandidateVerdict.VERIFIED, BUGGY: CandidateVerdict.VERIFICATION_FAILED}


def load_cli() -> dict:
    return runpy.run_path(str(SCRIPT))


class Factory:
    """A provider factory that records whether it was called."""

    def __init__(self, replies=()):
        self.provider = FakeProvider(list(replies))
        self.calls = 0

    def __call__(self, env_file):
        self.calls += 1
        return self.provider


@pytest.fixture
def workdir(tmp_path, monkeypatch):
    """A clean working directory: no real .env, no key in the environment."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    (tmp_path / "program.dfy").write_text(BUGGY, encoding="utf-8")
    return tmp_path


def repair_args(workdir, *extra):
    return ["repair", str(workdir / "program.dfy"), "--output", str(workdir / "runs"), *extra]


def usage_error(capsys, call) -> str:
    with pytest.raises(SystemExit) as raised:
        call()
    assert raised.value.code == 2
    return capsys.readouterr().err


# -- usage errors -----------------------------------------------------------------------------------


@pytest.mark.parametrize("command", ["repair", "translate"])
def test_approve_spec_without_a_terminal_is_a_usage_error_before_any_run(workdir, capsys, command):
    main = load_cli()["main"]
    factory = Factory()
    if command == "repair":
        argv = repair_args(workdir, "--approve-spec")
    else:
        (workdir / "req.md").write_text("Return x.", encoding="utf-8")
        argv = ["translate", "--requirements", "req.md", "--signature", "program.dfy", "--output",
                str(workdir / "runs"), "--approve-spec"]
    message = usage_error(capsys, lambda: main(argv, provider_factory=factory, isatty=lambda: False))
    assert "interactive terminal" in message
    assert factory.calls == 0 and not (workdir / "runs").exists()


def test_approve_spec_reads_the_real_stdin_by_default(workdir, capsys, monkeypatch):
    main = load_cli()["main"]
    monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)
    factory = Factory()
    usage_error(capsys, lambda: main(repair_args(workdir, "--approve-spec"), provider_factory=factory))
    assert factory.calls == 0


def test_approve_spec_and_approvals_are_mutually_exclusive(workdir, capsys):
    main = load_cli()["main"]
    (workdir / "approvals.json").write_text("[]", encoding="utf-8")
    factory = Factory()
    message = usage_error(capsys, lambda: main(
        repair_args(workdir, "--approve-spec", "--approvals", "approvals.json"), provider_factory=factory,
        isatty=lambda: True))
    assert "not allowed with" in message and factory.calls == 0


@pytest.mark.parametrize(("extra", "text"), [
    (["--execute"], "--execute needs --oracle"),
    (["--approvals", "missing.json"], "cannot read approvals"),
    (["--max-model-calls", "-1"], "max_model_calls"),
    (["--max-wall-seconds", "0"], "max_wall_seconds"),
    (["--oracle", "nope"], "invalid choice"),
])
def test_bad_repair_arguments(workdir, capsys, extra, text):
    main = load_cli()["main"]
    factory = Factory()
    assert text in usage_error(capsys, lambda: main(repair_args(workdir, *extra), provider_factory=factory))
    assert factory.calls == 0 and not (workdir / "runs").exists()


def test_a_missing_program_is_a_usage_error(workdir, capsys):
    main = load_cli()["main"]
    factory = Factory()
    message = usage_error(capsys, lambda: main(["repair", "absent.dfy"], provider_factory=factory))
    assert "cannot read" in message and factory.calls == 0


def test_evaluate_refuses_an_existing_output_and_an_unknown_suite(workdir, capsys):
    main = load_cli()["main"]
    factory = Factory()
    (workdir / "eval").mkdir()
    assert "already exists" in usage_error(capsys, lambda: main(
        ["evaluate", "--output", "eval"], provider_factory=factory))
    assert "unknown suite" in usage_error(capsys, lambda: main(
        ["evaluate", "--output", "new", "--suite", "nope"], provider_factory=factory))
    assert "--repetitions" in usage_error(capsys, lambda: main(
        ["evaluate", "--output", "new", "--repetitions", "0"], provider_factory=factory))
    assert factory.calls == 0 and not (workdir / "new").exists()


def test_a_missing_key_is_a_configuration_error(workdir, capsys):
    main = load_cli()["main"]
    assert main(repair_args(workdir)) == 2
    captured = capsys.readouterr()
    assert "LLM_API_KEY" in captured.err and not (workdir / "runs").exists()


# -- runs -------------------------------------------------------------------------------------------


def test_repair_end_to_end_with_the_key_from_env_file(workdir, capsys, monkeypatch):
    """The real provider factory gets the key from .env; the key reaches no file and no output."""
    built = []

    class Provider(FakeProvider):
        def __init__(self, settings, *, api_key):
            built.append((settings, api_key))
            super().__init__([corrector_reply(FIXED)], settings=settings)

    monkeypatch.setattr(dafny_agents.llm, "OpenAICompatibleProvider", Provider)
    (workdir / ".env").write_text(f"LLM_API_KEY={SENTINEL}\nLLM_MODEL=fake-model\n", encoding="utf-8")
    main = load_cli()["main"]  # imports the patched class
    stubs = Stubs(VERDICTS, fuzz={BUGGY: WRONG})
    code = main(repair_args(workdir, "--oracle", "max_integer", "--execute", "--fuzz-cases", "3"),
                tools=stubs.tools())
    out = capsys.readouterr()
    assert code == 0
    assert [key for _, key in built] == [SENTINEL] and built[0][0].model == "fake-model"
    assert "Status: VERIFIED_UNREVIEWED_CONTRACT" in out.out
    assert "Corrector diagnosis: implementation_bug" in out.out
    assert SENTINEL not in out.out + out.err
    (run_dir,) = (workdir / "runs").iterdir()
    assert (run_dir / "final.dfy").read_text(encoding="utf-8") == FIXED
    run = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    assert run["settings"]["allow_execution"] is True and run["settings"]["fuzz_random_count"] == 3
    assert run["inputs"]["oracle_id"] == "max_integer"
    assert run["llm"]["api_key_env"] == "LLM_API_KEY"
    written = [path for path in workdir.rglob("*") if path.is_file() and path.name != ".env"]
    assert len(written) > 4
    for path in written:
        assert SENTINEL not in path.read_text(encoding="utf-8", errors="replace"), path


@pytest.mark.parametrize("comment", ["", EOFError])
def test_approve_spec_on_a_terminal_records_the_approval(workdir, capsys, comment):
    main = load_cli()["main"]
    answers = iter(["y", comment])
    prompts = []

    def read(prompt):
        prompts.append(prompt)
        item = next(answers)
        if item is EOFError:  # Ctrl-D at the optional comment keeps the approval
            raise EOFError
        return item

    factory = Factory([prover_reply(BUGGY, "Looks wrong."), corrector_reply(FIXED)])
    code = main(repair_args(workdir, "--approve-spec", "--reviewer", "Reviewer"), provider_factory=factory,
                tools=Stubs(VERDICTS).tools(), isatty=lambda: True, read=read)
    out = capsys.readouterr().out
    assert code == 0 and "Status: VERIFIED_UNTESTED" in out
    assert render_contract(CONTRACT) in out and CONTRACT.sha256 in out
    assert prompts[0].startswith("Approve this contract? [y/N]")
    (run_dir,) = (workdir / "runs").iterdir()
    (approval,) = [json.loads(line) for line in (run_dir / "approvals.jsonl").read_text().splitlines()]
    assert approval["reviewer"] == "Reviewer" and approval["how"] == "interactive"
    assert approval["sha256"] == CONTRACT.sha256


@pytest.mark.parametrize("answers", [["n", "The postcondition is too weak."], EOFError])
def test_declining_on_a_terminal_rejects_the_contract(workdir, capsys, answers):
    main = load_cli()["main"]

    def read(prompt):
        if answers is EOFError:
            raise EOFError
        return answers.pop(0)

    factory = Factory()
    code = main(repair_args(workdir, "--approve-spec", "--reviewer", "Reviewer"), provider_factory=factory,
                tools=Stubs(VERDICTS).tools(), isatty=lambda: True, read=read)
    assert code == 1 and "Status: CONTRACT_REJECTED_BY_REVIEWER" in capsys.readouterr().out
    assert factory.provider.requests == []


def test_an_approvals_file_marks_the_contract_reviewed(workdir, capsys):
    main = load_cli()["main"]
    stamp = "2026-12-10T00:00:00+00:00"
    records = [{"sha256": "f" * 64, "reviewer": "Other", "timestamp": stamp, "how": "x"},
               {"sha256": CONTRACT.sha256, "reviewer": "Reviewer", "timestamp": stamp,
                "how": "approvals_file"}]
    text = "\n".join(json.dumps(item) for item in records)
    (workdir / "approvals.jsonl").write_text(text, encoding="utf-8")
    factory = Factory([prover_reply(BUGGY, "Looks wrong."), corrector_reply(FIXED)])
    code = main(repair_args(workdir, "--approvals", "approvals.jsonl", "--max-model-calls", "5"),
                provider_factory=factory, tools=Stubs(VERDICTS).tools())
    assert code == 0 and "Status: VERIFIED_UNTESTED" in capsys.readouterr().out
    (run_dir,) = (workdir / "runs").iterdir()
    run = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    assert run["contract_reviewed"] is True and run["budget"]["max_model_calls"] == 5
    assert run["settings"]["approvals_supplied"] == 2


def test_an_unfinished_run_exits_one(workdir, capsys):
    main = load_cli()["main"]
    factory = Factory([prover_reply(BUGGY, "Looks wrong.")])
    code = main(repair_args(workdir, "--max-model-calls", "1"), provider_factory=factory,
                tools=Stubs(VERDICTS).tools())
    assert code == 1 and "Status: BUDGET_EXHAUSTED (max_model_calls)" in capsys.readouterr().out


def test_translate_reads_requirements_and_signature(workdir, capsys):
    from pipeline_testkit import SIGNATURE, translator_reply

    main = load_cli()["main"]
    (workdir / "req.md").write_text("Return x unchanged.", encoding="utf-8")
    (workdir / "sig.dfy").write_text(SIGNATURE + "\n", encoding="utf-8")
    factory = Factory([translator_reply(FIXED)])
    code = main(["translate", "--requirements", "req.md", "--signature", "sig.dfy", "--output", "runs"],
                provider_factory=factory, tools=Stubs(VERDICTS).tools())
    assert code == 0 and "VERIFIED_UNREVIEWED_CONTRACT" in capsys.readouterr().out
    prompt = factory.provider.requests[0].messages[-1].content
    assert "Return x unchanged." in prompt and SIGNATURE in prompt
