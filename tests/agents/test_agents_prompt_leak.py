"""Phase-A smoke test: no paths, variant names or benchmark IDs reach rendered prompt text.

This denylist cannot catch paraphrased reference text; 06.5's differential leak test can.
"""

import json
import re
from pathlib import Path

import pytest

from dafny_agents.agents.messages import (
    AgentInput,
    AttemptSummary,
    FuzzFailureView,
    diagnostics_view,
)
from dafny_agents.agents.prompting import (
    SYSTEM_PREAMBLE,
    render_candidate,
    render_diagnostics,
    render_fuzz_failures,
    render_history,
    render_json_example,
    render_sections,
)
from dafny_agents.agents.schemas import CorrectorResponse, ProverResponse, TranslatorResponse
from dafny_agents.verification.dafny_runner import VerificationResult
from dafny_agents.verification.diagnostics import classify_result

BENCHMARKS = Path(__file__).resolve().parents[2] / "benchmarks"
BENCHMARK_IDS = sorted(path.name for path in BENCHMARKS.iterdir() if path.is_dir())
FRAGMENTS = ("benchmarks/", "benchmarks\\", "evaluation/", "evaluation\\", "requirements.md",
             "verified.dfy", "buggy.dfy", "incomplete.dfy", "buggy_benchmarks")
DFY_NAME = re.compile(r"[\w.-]+\.dfy")


def _dirty_messages(benchmark):
    return [
        rf"C:\Users\Jane Doe\repo\benchmarks\{benchmark}\buggy.dfy(3,5): a postcondition could not be proved",
        rf"\\?\D:\work\benchmarks\{benchmark}\verified.dfy(7,2): assertion might not hold",
        f"/home/user/repo/benchmarks/{benchmark}/incomplete.dfy(4,1): index out of range",
        f"related location: benchmarks/{benchmark}/requirements.md and evaluation/buggy_benchmarks.md",
        rf"see ..\benchmarks\{benchmark}\buggy.dfy; also verified.dfy",
        f"directory benchmarks/{benchmark} and evaluation/ were scanned",
        rf"folder benchmarks\{benchmark}\ is missing",
    ]


def _outcome(messages):
    lines = [json.dumps({"type": "diagnostic", "value": {
        "source": "Verifier", "severity": 1, "defaultFormatMessage": message,
        "location": {"filename": f"/tmp/benchmarks/x/{index}.dfy",
                     "range": {"start": {"line": 3, "character": 1}}},
    }}) for index, message in enumerate(messages)]
    summary = "Dafny program verifier finished with 0 verified, 7 errors"
    lines.append(json.dumps({"type": "status", "value": summary}))
    return classify_result(VerificationResult(4, 1.0, stdout="\n".join(lines), stderr=""))


def _render(task: AgentInput) -> str:
    return "\n".join([
        SYSTEM_PREAMBLE,
        *(render_json_example(model.EXAMPLE) for model in (TranslatorResponse, ProverResponse,
                                                           CorrectorResponse)),
        render_sections([
            ("Requirements", task.requirements),
            ("Required signature", task.signature),
            ("Candidate", render_candidate(task.candidate_source)),
            ("Dafny diagnostics", render_diagnostics(task.diagnostics)),
            ("Failing test cases", render_fuzz_failures(task.fuzz_failures)),
            ("Earlier attempts", render_history(task.history)),
        ]),
    ])


def test_benchmark_ids_were_found():
    assert len(BENCHMARK_IDS) >= 3


@pytest.mark.parametrize("benchmark", BENCHMARK_IDS)
def test_rendered_prompt_has_no_paths_variant_names_or_benchmark_ids(benchmark):
    folder = BENCHMARKS / benchmark
    source = (folder / "buggy.dfy").read_text(encoding="utf-8")
    messages = _dirty_messages(benchmark)
    outcome = _outcome(messages)

    # The fixtures really are dirty before rendering.
    raw = "\n".join(item.message for item in outcome.diagnostics)
    assert benchmark in raw and "benchmarks/" in raw and "benchmarks\\" in raw
    assert "buggy.dfy" in outcome.raw.stdout and "requirements.md" in raw

    signature = source.splitlines()[0]
    task = AgentInput(
        requirements=(folder / "requirements.md").read_text(encoding="utf-8"),
        signature=signature,
        candidate_source=source,
        frozen_contract=None,
        diagnostics=diagnostics_view(outcome, source),
        fuzz_failures=(FuzzFailureView(([3, 1], 1), 0, "wrong_result",
                                       f"see benchmarks/{benchmark}/requirements.md"),),
        history=(AttemptSummary(source, messages[0]), AttemptSummary(None, messages[3])),
    )
    prompt = _render(task)

    for fragment in FRAGMENTS:
        assert fragment not in prompt, fragment
    for benchmark_id in BENCHMARK_IDS:
        assert benchmark_id not in prompt, benchmark_id
    assert set(DFY_NAME.findall(prompt)) == {"candidate.dfy"}
    assert "a postcondition could not be proved" in prompt  # the useful text survives
