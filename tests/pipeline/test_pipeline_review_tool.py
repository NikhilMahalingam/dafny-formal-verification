"""``evaluation/agents/review_contracts.py``: a TTY-only helper that writes reviewed contracts (ruling 14).

Every test works in ``tmp_path``; the real ``reviewed_contracts.json`` is never touched.
"""

import importlib.util
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pipeline_testkit import no_dafny  # noqa: F401  (autouse)

from dafny_agents.agents.prompting import render_contract
from dafny_agents.safeguards.specification import FrozenSpecification

TOOL = Path(__file__).resolve().parents[2] / "evaluation" / "agents" / "review_contracts.py"
STAMP = datetime(2026, 12, 10, 9, 30, tzinfo=UTC)
SIGNATURE = "method Copy(x: int) returns (r: int)"


def _load():
    name = "dafny_agents_review_contracts"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, TOOL)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


tool = _load()


def contract(tag: str) -> FrozenSpecification:
    return FrozenSpecification("Copy", SIGNATURE, (("ensures", f"ensures r == x // {tag}"),), (),
                               (tag * 64)[:64])


def freeze(source: str) -> FrozenSpecification:
    """Each source names its contract on the first line: ``// contract a``."""
    return contract(source.splitlines()[0].split()[-1])


def make_tree(root: Path) -> Path:
    benchmarks = []
    for benchmark, variants in {"max_integer": {"verified": "a", "buggy": "a"},
                                "array_max": {"buggy": "b", "verified": "b", "incomplete": "c"}}.items():
        folder = root / "benchmarks" / benchmark
        folder.mkdir(parents=True)
        (folder / "requirements.md").write_text("Requirements.", encoding="utf-8")
        entries = []
        for label, tag in variants.items():
            (folder / f"{label}.dfy").write_text(f"// contract {tag}\n", encoding="utf-8")
            entries.append({"implementation": f"benchmarks/{benchmark}/{label}.dfy",
                            "expected_verification": "pass" if label == "verified" else "fail",
                            "classification": "correct" if label == "verified" else "implementation_bug"})
        benchmarks.append({"id": benchmark, "requirements": f"benchmarks/{benchmark}/requirements.md",
                           "variants": entries})
    (root / "evaluation").mkdir()
    (root / "evaluation" / "benchmark_manifest.json").write_text(json.dumps({"benchmarks": benchmarks}),
                                                                 encoding="utf-8")
    return root


def answers(*items):
    replies = list(items)
    prompts = []

    def read(prompt):
        prompts.append(prompt)
        item = replies.pop(0)
        if item is EOFError:
            raise EOFError
        return item
    read.prompts = prompts
    return read


def run(root, read, *argv, isatty=lambda: True):
    return tool.main(list(argv), root=root, isatty=isatty, read=read, freeze=freeze, now=lambda: STAMP)


def output(root: Path) -> Path:
    return root / "evaluation" / "agents" / "reviewed_contracts.json"


def test_it_needs_a_terminal(tmp_path, capsys):
    root = make_tree(tmp_path)
    with pytest.raises(SystemExit) as raised:
        run(root, answers(), "--reviewer", "R", isatty=lambda: False)
    assert raised.value.code == 2 and "interactive terminal" in capsys.readouterr().err
    assert not output(root).exists()


def test_each_distinct_contract_is_shown_and_asked_once(tmp_path, capsys):
    root = make_tree(tmp_path)
    read = answers("y", "Y", "n")
    assert run(root, read, "--reviewer", "Chenhao") == 0
    out = capsys.readouterr().out
    assert len(read.prompts) == 3  # a; b; c (the incomplete variant freezes differently)
    for tag in "abc":
        assert render_contract(contract(tag)) in out and contract(tag).sha256 in out
    assert "== max_integer (verified, buggy) ==" in out
    assert "== array_max (verified, buggy) ==" in out  # the reference comes first
    assert "== array_max (incomplete) ==" in out
    records = json.loads(output(root).read_text(encoding="utf-8"))
    assert records == [
        {"sha256": contract("a").sha256, "reviewer": "Chenhao", "timestamp": STAMP.isoformat(),
         "how": "reviewed_contracts"},
        {"sha256": contract("b").sha256, "reviewer": "Chenhao", "timestamp": STAMP.isoformat(),
         "how": "reviewed_contracts"},
    ]
    from dafny_agents.pipeline import load_approvals

    assert [item.sha256 for item in load_approvals(output(root))] == [contract("a").sha256,
                                                                       contract("b").sha256]


def test_it_never_overwrites_without_force(tmp_path, capsys):
    root = make_tree(tmp_path)
    output(root).parent.mkdir(parents=True)
    output(root).write_text("[]", encoding="utf-8")
    read = answers()
    with pytest.raises(SystemExit) as raised:
        run(root, read, "--reviewer", "R")
    assert raised.value.code == 2 and "--force" in capsys.readouterr().err
    assert read.prompts == [] and output(root).read_text(encoding="utf-8") == "[]"
    assert run(root, answers("y", "y", "y"), "--reviewer", "R", "--force") == 0
    assert len(json.loads(output(root).read_text(encoding="utf-8"))) == 3


def test_nothing_approved_writes_nothing(tmp_path, capsys):
    root = make_tree(tmp_path)
    assert run(root, answers("n", "", EOFError), "--reviewer", "R") == 1
    assert "nothing written" in capsys.readouterr().out
    assert not output(root).exists()


def test_a_chosen_output_path(tmp_path):
    root = make_tree(tmp_path / "root")
    target = tmp_path / "elsewhere" / "approvals.json"
    assert run(root, answers("y", "n", "n"), "--reviewer", "R", "--output", str(target)) == 0
    assert len(json.loads(target.read_text(encoding="utf-8"))) == 1
    assert not output(root).exists()


def test_an_empty_reviewer_name_is_refused(tmp_path, capsys):
    root = make_tree(tmp_path)
    with pytest.raises(SystemExit):
        run(root, answers(), "--reviewer", "  ")
    assert "--reviewer" in capsys.readouterr().err


def test_the_default_terminal_check_reads_stdin(tmp_path, capsys, monkeypatch):
    root = make_tree(tmp_path)
    monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)
    with pytest.raises(SystemExit) as raised:
        tool.main(["--reviewer", "R"], root=root, read=answers(), freeze=freeze)
    assert raised.value.code == 2 and not output(root).exists()
