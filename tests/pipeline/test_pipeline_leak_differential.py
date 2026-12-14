"""Differential leak test (06.5 test 5): private inputs never change what is sent to the model.

The real ``evaluate`` command runs twice over a fake benchmark tree, with ``FakeProvider`` and
stubbed Dafny and fuzzer. Only private inputs change between the runs: manifest classifications
and expected outcomes, the evaluation notes, the reference sources, the holdout inputs, and the
benchmark directory names (Windows-style in the second run). The outbound requests, retries
included, must be byte-identical.
"""

import json
import runpy
from dataclasses import asdict
from pathlib import Path

from pipeline_testkit import (  # noqa: F401  (no_dafny is an autouse fixture)
    BUGGY,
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
from dafny_agents.llm.errors import ProviderUnavailable
from dafny_agents.llm.testing import FakeProvider

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "run_agents.py"
INCOMPLETE = program("r := x; // the proof is missing")
REFERENCE_MARKER = "// PRIVATE-REFERENCE-7f3a"
NOTES_MARKER = "PRIVATE-NOTES-91c2"
BENCHMARKS = ("max_integer", "linear_search")

PUBLIC = {"requirements.md": "Return x.\n", "signature.dfy": "method Copy(x: int) returns (r: int)\n",
          "buggy.dfy": BUGGY, "incomplete.dfy": INCOMPLETE}

FIRST = {
    "directories": {"max_integer": "benchmarks/max_integer", "linear_search": "benchmarks/linear_search"},
    "separator": "/",
    "classes": {"verified": ("correct", "pass"), "buggy": ("implementation_bug", "fail"),
                "incomplete": ("incomplete_proof", "fail")},
    "notes": ("evaluation/buggy_benchmarks.md", "Notes."),
    "reference": FIXED,
    "holdout_seed": [],
}
SECOND = {
    "directories": {"max_integer": "Private Benchmarks/Secret Max Dir",
                    "linear_search": "Private Benchmarks/needle-hidden"},
    "separator": "\\",
    "classes": {"verified": ("implementation_bug", "fail"), "buggy": ("correct", "pass"),
                "incomplete": ("implementation_bug", "pass")},
    "notes": ("evaluation/secret notes.md", f"The buggy variant breaks on ties. {NOTES_MARKER}"),
    "reference": FIXED + REFERENCE_MARKER + "\n",
    "holdout_seed": ["--holdout-seed", "99"],
}


def build(root: Path, private: dict) -> Path:
    entries = []
    for benchmark in BENCHMARKS:
        directory = private["directories"][benchmark]
        folder = root.joinpath(*directory.split("/"))
        folder.mkdir(parents=True)
        for name, text in {**PUBLIC, "verified.dfy": private["reference"]}.items():
            (folder / name).write_text(text, encoding="utf-8")
        base = private["separator"].join(directory.split("/")) + private["separator"]
        entries.append({
            "id": benchmark, "requirements": base + "requirements.md",
            "input_constraints": private["notes"][1], "oracle": f"private.{benchmark}",
            "variants": [{"implementation": base + f"{label}.dfy", "classification": classification,
                          "expected_verification": expected}
                         for label, (classification, expected) in private["classes"].items()],
        })
    notes, text = private["notes"]
    (root / "evaluation").mkdir()
    root.joinpath(*notes.split("/")).write_text(text, encoding="utf-8")
    (root / "evaluation" / "benchmark_manifest.json").write_text(
        json.dumps({"evaluation_notes": notes, "benchmarks": entries}), encoding="utf-8")
    return root


def script() -> list:
    """Per benchmark: translate (one retry), verified (no call), buggy (Corrector), incomplete (Prover)."""
    one = [ProviderUnavailable("the endpoint is down"), translator_reply(FIXED), corrector_reply(FIXED),
           prover_reply(PROVED)]
    return one * len(BENCHMARKS)


class Adequacy:
    def __init__(self):
        self.references = []

    def __call__(self, reference, candidate, *, buggy_source=None):
        self.references.append(reference)
        return type("Report", (), {"verdict": "adequate"})()


def evaluate(root: Path, output: Path, private: dict):
    verdicts = {FIXED: CandidateVerdict.VERIFIED, SECOND["reference"]: CandidateVerdict.VERIFIED,
                PROVED: CandidateVerdict.VERIFIED, BUGGY: CandidateVerdict.VERIFICATION_FAILED,
                INCOMPLETE: CandidateVerdict.VERIFICATION_FAILED}
    stubs = Stubs(verdicts, fuzz={BUGGY: WRONG})
    provider = FakeProvider(script())
    adequacy = Adequacy()
    main = runpy.run_path(str(SCRIPT))["main"]
    code = main(["evaluate", "--suite", "all", "--repetitions", "1", "--execute", "--fuzz-cases", "5",
                 "--output", str(output), *private["holdout_seed"]],
                provider_factory=lambda env_file: provider, tools=stubs.tools(), root=root, adequacy=adequacy)
    assert code == 0 and provider.remaining == 0
    return provider, stubs, adequacy


def outbound(provider: FakeProvider) -> bytes:
    return json.dumps([asdict(request) for request in provider.requests], sort_keys=True).encode("utf-8")


def test_private_inputs_do_not_change_outbound_requests(tmp_path, capsys):
    first, first_stubs, first_adequacy = evaluate(build(tmp_path / "a", FIRST), tmp_path / "a-out", FIRST)
    second, second_stubs, second_adequacy = evaluate(build(tmp_path / "b", SECOND), tmp_path / "b-out",
                                                     SECOND)
    capsys.readouterr()

    # the private inputs did reach the harness ...
    rows = [[json.loads(line) for line in (tmp_path / out / "results.jsonl").read_text().splitlines()]
            for out in ("a-out", "b-out")]
    assert [row["classification"] for row in rows[0]] != [row["classification"] for row in rows[1]]
    assert first_adequacy.references != second_adequacy.references
    holdouts = [(tmp_path / out / "holdout" / "max_integer.json").read_text() for out in ("a-out", "b-out")]
    assert holdouts[0] != holdouts[1]

    # ... and the requests to the model are byte-identical, the retry included
    assert len(first.requests) == 4 * len(BENCHMARKS)
    assert first.requests[0].messages == first.requests[1].messages  # the backoff retry
    assert first_stubs.sleeps == second_stubs.sleeps == [5, 5]
    assert outbound(first) == outbound(second)

    sent = outbound(second).decode("utf-8")
    calls = "".join(path.read_text(encoding="utf-8") for path in (tmp_path / "b-out").rglob("calls.jsonl"))
    for secret in (REFERENCE_MARKER, NOTES_MARKER, "Secret Max Dir", "needle-hidden", "Private Benchmarks",
                   "private.", str(tmp_path)):
        assert secret not in sent and secret not in calls
