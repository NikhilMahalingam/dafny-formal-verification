import dataclasses
import json

import pytest

from dafny_agents.agents.messages import (
    FEEDBACK_MAX_BYTES,
    PROPOSAL_MAX_BYTES,
    TRUNCATION_MARKER,
    AgentInput,
    AttemptSummary,
    DiagnosticView,
    diagnostics_view,
    scrub_paths,
    truncate_utf8,
)
from dafny_agents.verification.dafny_runner import VerificationResult
from dafny_agents.verification.diagnostics import classify_result


def _diagnostic(message, *, line=2, column=4, filename="candidate.dfy"):
    return json.dumps({
        "type": "diagnostic",
        "value": {
            "source": "Verifier", "severity": 1, "defaultFormatMessage": message,
            "location": {"filename": filename, "range": {"start": {"line": line, "character": column}}},
        },
    })


def _outcome(*records, summary="Dafny program verifier finished with 0 verified, 1 error"):
    stdout = "\n".join([*records, json.dumps({"type": "status", "value": summary})])
    return classify_result(VerificationResult(4, 1.0, stdout=stdout, stderr="raw stderr text"))


@pytest.mark.parametrize(("message", "expected"), [
    (r"C:\Users\Jane Doe\AppData\Local\Temp\tmp1\buggy.dfy(12,3): Error",
     "candidate.dfy(12,3): Error"),
    (r"\\?\C:\work\benchmarks\array_max\verified.dfy(1,1): note", "candidate.dfy(1,1): note"),
    (r"\\server\share\benchmarks\x\incomplete.dfy", "candidate.dfy"),
    ("/home/u/proj/benchmarks/linear_search/verified.dfy(3,4): Error", "candidate.dfy(3,4): Error"),
    ("/tmp/tmpq/candidate.dfy", "candidate.dfy"),
    ("see benchmarks/array_max/buggy.dfy", "see candidate.dfy"),
    (r"see benchmarks\max_integer\requirements.md", "see candidate.dfy"),
    ("see evaluation/buggy_benchmarks.md", "see candidate.dfy"),
    ("file buggy.dfy; requirements.md", "file candidate.dfy; candidate.dfy"),
    ("C:/Users/x/y.dfy", "candidate.dfy"),
    ("candidate.dfy(12,3): x", "candidate.dfy(12,3): x"),
    ("in benchmarks/array_max", "in candidate.dfy"),
    (r"dir benchmarks\array_max\ missing", "dir candidate.dfy missing"),
    ("see evaluation/ notes", "see candidate.dfy notes"),
    ("sum/values.Length", "sum/values.Length"),
    ("a[i]/values.Length", "a[i]/values.Length"),
    ("x/y/z and f(x)/y/z", "x/y/z and f(x)/y/z"),
    ("possible division by zero in a/b or x / 2 or a[i]/2",
     "possible division by zero in a/b or x / 2 or a[i]/2"),
    ("a postcondition could not be proved on this return path",
     "a postcondition could not be proved on this return path"),
])
def test_scrub_paths_replaces_every_path_and_file_name(message, expected):
    assert scrub_paths(message) == expected


def test_diagnostics_view_keeps_position_category_message_and_source_line():
    source = "method M()\n  ensures false\n{\n}\n"
    outcome = _outcome(_diagnostic(
        r"C:\Temp\tmp9\buggy.dfy(2,4): a postcondition could not be proved", line=2, column=2,
        filename=r"C:\Temp\tmp9\buggy.dfy"))

    views = diagnostics_view(outcome, source)

    assert views == (DiagnosticView(
        line=2, column=2, category="postcondition",
        message="candidate.dfy(2,4): a postcondition could not be proved",
        source_line="  ensures false",
    ),)
    assert all("raw stderr" not in str(view) and "Temp" not in str(view) for view in views)


def test_diagnostics_view_guards_out_of_range_and_missing_lines_and_bounds_length():
    long_line = "x" * 1000
    outcome = _outcome(
        _diagnostic("out of range", line=99),
        _diagnostic("long", line=1),
        json.dumps({"type": "diagnostic", "value": {
            "source": "Verifier", "severity": 1, "defaultFormatMessage": "no location"}}),
    )
    views = diagnostics_view(outcome, long_line)
    assert views[0].source_line is None
    assert len(views[1].source_line.encode()) <= 200 and views[1].source_line.endswith(TRUNCATION_MARKER)
    assert views[2].line is None and views[2].source_line is None


def test_truncate_utf8_never_splits_a_character_and_respects_the_budget():
    text = "é" * 100
    out = truncate_utf8(text, 51)
    assert len(out.encode()) <= 51
    assert out.endswith(TRUNCATION_MARKER)
    assert truncate_utf8("short", 10) == "short"
    assert len(truncate_utf8("x" * 50, 5).encode()) <= 5


def test_attempt_summary_truncates_proposal_and_feedback_in_bytes():
    summary = AttemptSummary(proposal="p" * 10_000, feedback="f" * 10_000)
    assert len(summary.proposal.encode()) <= PROPOSAL_MAX_BYTES
    assert len(summary.feedback.encode()) <= FEEDBACK_MAX_BYTES
    assert summary.proposal.endswith(TRUNCATION_MARKER)
    assert AttemptSummary(proposal=None, feedback="ok") == AttemptSummary(None, "ok")


def test_attempt_summary_scrubs_feedback_before_truncating_but_keeps_the_proposal():
    path = "/home/u/repo/benchmarks/array_max/buggy.dfy"
    summary = AttemptSummary(proposal=f"// {path}\nmethod M() {{}}",
                             feedback="f" * (FEEDBACK_MAX_BYTES - 60) + f" {path}(3,4): error")
    assert "benchmarks" not in summary.feedback and "array_max" not in summary.feedback
    assert summary.proposal.startswith(f"// {path}")


def test_agent_modules_do_not_load_safeguards_at_run_time():
    import subprocess
    import sys

    code = ("import sys, dafny_agents.agents.messages, dafny_agents.agents.schemas, "
            "dafny_agents.agents.prompting, dafny_agents.agents.base; "
            "print([name for name in sys.modules if 'safeguards' in name])")
    output = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert output.stdout.strip() == "[]"


def test_agent_input_has_no_field_for_ground_truth():
    assert [field.name for field in dataclasses.fields(AgentInput)] == [
        "requirements", "signature", "candidate_source", "frozen_contract",
        "diagnostics", "fuzz_failures", "history",
    ]
    task = AgentInput(requirements="r", signature=None, candidate_source=None, frozen_contract=None)
    assert task.diagnostics == task.fuzz_failures == task.history == ()
    with pytest.raises(dataclasses.FrozenInstanceError):
        task.requirements = "x"
