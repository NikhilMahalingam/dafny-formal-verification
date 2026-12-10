"""One live ``repair`` run (06.5) on ``array_max/buggy.dfy`` through the CLI, with Dafny 4.11.

Needs ``LLM_API_KEY`` in the environment and Dafny on PATH; skipped otherwise. Settings come
from the environment only (the test points ``--env-file`` at a missing file). The status is
recorded, not asserted: a live model may fail to repair the program.
"""

import json
import os
import runpy
import shutil
from pathlib import Path

import pytest

from dafny_agents.pipeline import PipelineStatus

pytestmark = [
    pytest.mark.llm_live,
    pytest.mark.dafny_integration,
    pytest.mark.skipif(not os.environ.get("LLM_API_KEY"), reason="LLM_API_KEY is not set"),
    pytest.mark.skipif(shutil.which("dafny") is None, reason="Dafny is not on PATH"),
]
ROOT = Path(__file__).resolve().parents[2]


def test_one_live_repair_of_array_max(tmp_path, capsys):
    main = runpy.run_path(str(ROOT / "scripts" / "run_agents.py"))["main"]
    code = main(["repair", str(ROOT / "benchmarks" / "array_max" / "buggy.dfy"),
                 "--requirements", str(ROOT / "benchmarks" / "array_max" / "requirements.md"),
                 "--oracle", "array_max", "--execute", "--fuzz-cases", "20",
                 "--output", str(tmp_path / "runs"), "--env-file", str(tmp_path / "no.env")])
    out = capsys.readouterr().out
    print(out)  # recorded for the 06.5 evaluation (run with -s to see it)
    assert code in (0, 1)
    (run_dir,) = (tmp_path / "runs").iterdir()
    run = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    assert run["status"] in {status.value for status in PipelineStatus}
    assert run["totals"]["model_calls"] >= 1 and (run_dir / "calls.jsonl").is_file()
    key = os.environ["LLM_API_KEY"]
    for path in run_dir.rglob("*"):
        if path.is_file():
            assert key not in path.read_text(encoding="utf-8", errors="replace"), path
