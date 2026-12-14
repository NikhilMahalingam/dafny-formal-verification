"""Run records (06.5): one directory per run, written with create-new semantics.

Layout of ``<output_root>/<UTC timestamp>-<run id>/``:

- ``run.json``: inputs (SHA-256 values and the neutral candidate text), settings, budget, git
  commit, Dafny version, LLM settings (key variable name only), final status and totals.
- ``steps.jsonl``: one ``StepRecord`` per line.
- ``calls.jsonl``: every outbound model request and its reply (``RecordingProvider``).
- ``candidates/NNN.dfy``: every proposed program, byte-exact, numbered from 001.
- ``approvals.jsonl``: every ``ContractApproval`` used in the run (loadable by ``load_approvals``).
- ``final.dfy``: the final program, when there is one.
"""

import json
import re
import subprocess
from dataclasses import asdict, dataclass, field
from datetime import datetime
from hashlib import sha256
from os import PathLike
from pathlib import Path

from .._dafny_process import run_dafny
from .review import ContractApproval

RECORD_VERSION = 1
RUN_FILE = "run.json"
STEPS_FILE = "steps.jsonl"
CALLS_FILE = "calls.jsonl"
APPROVALS_FILE = "approvals.jsonl"
FINAL_FILE = "final.dfy"
CANDIDATES_DIR = "candidates"
_COMMIT = re.compile(r"[0-9a-f]{40}")


def text_sha256(text: str) -> str:
    """SHA-256 of ``text`` as UTF-8, the same digest ``evaluate_candidate`` records."""
    return sha256(text.encode("utf-8", errors="surrogatepass")).hexdigest()


def git_commit() -> str | None:
    """The commit of the checkout this package runs from; None on any failure."""
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=Path(__file__).resolve().parent, capture_output=True,
            text=True, timeout=10, stdin=subprocess.DEVNULL, check=False,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    commit = result.stdout.strip()
    return commit if result.returncode == 0 and _COMMIT.fullmatch(commit) else None


def dafny_version() -> str | None:
    """The first line of ``dafny --version``; None on any failure."""
    try:
        result = run_dafny(["--version"], timeout=30)
    except (OSError, ValueError):
        return None
    lines = result.stdout.strip().splitlines()
    if result.error is not None or result.exit_code != 0 or not lines:
        return None
    return lines[0].strip() or None


@dataclass(frozen=True)
class CallAttempt:
    """One outbound request inside a step (a backoff retry is a second one)."""

    status: str  # AgentStatus value
    error_type: str | None
    usage: dict[str, int | None]  # the usage counted against the budget
    usage_estimated: bool  # True when the server reported no usage
    finish_reason: str | None
    latency_seconds: float
    is_retry: bool


@dataclass(frozen=True)
class StepRecord:
    """One pipeline step. ``feedback`` is exactly the model-safe text that went into history."""

    index: int
    kind: str  # input, translate, prove, correct, fuzz, review, final
    agent: str | None = None  # translator | prover | corrector; None for tool-only steps
    agent_status: str | None = None
    agent_error: str | None = None
    prompt_version: str | None = None
    calls: tuple[CallAttempt, ...] = ()
    response: dict[str, object] | None = None  # parsed reply without the program text
    diagnosis: str | None = None  # Corrector only
    candidate: str | None = None  # relative path under the run directory
    candidate_sha256: str | None = None
    verdict: str | None = None
    feedback: str | None = None
    feedback_evaluation: dict[str, object] | None = None  # ruling 9/12: Dafny run for feedback only
    adopted: bool = False
    fuzz: dict[str, object] | None = None
    detail: dict[str, object] = field(default_factory=dict)
    elapsed_seconds: float | None = None

    def to_json(self) -> str:
        return json.dumps(asdict(self), ensure_ascii=False, default=str)


def _write_new(path: Path, data: bytes) -> None:
    with path.open("xb") as handle:
        handle.write(data)


class RunRecorder:
    """Creates a fresh run directory and writes into it without overwriting anything."""

    def __init__(self, output_root: str | PathLike[str], started: datetime, run_id: str) -> None:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", run_id):
            raise ValueError("run_id must be 1-64 letters, digits, '-' or '_'")
        root = Path(output_root)
        root.mkdir(parents=True, exist_ok=True)
        self.run_dir = root / f"{started.strftime('%Y%m%dT%H%M%SZ')}-{run_id}"
        self.run_dir.mkdir()  # FileExistsError: never reuse a run directory
        (self.run_dir / CANDIDATES_DIR).mkdir()
        _write_new(self.run_dir / STEPS_FILE, b"")
        self._candidates = 0
        self._steps = 0

    @property
    def calls_path(self) -> Path:
        return self.run_dir / CALLS_FILE

    def next_step_index(self) -> int:
        return self._steps + 1

    def write_candidate(self, source: str) -> str:
        """Store a proposed program byte-exact; returns its path relative to the run directory."""
        self._candidates += 1
        relative = f"{CANDIDATES_DIR}/{self._candidates:03d}.dfy"
        _write_new(self.run_dir / CANDIDATES_DIR / f"{self._candidates:03d}.dfy",
                   source.encode("utf-8", errors="surrogatepass"))
        return relative

    def append_step(self, step: StepRecord) -> None:
        self._steps += 1
        with (self.run_dir / STEPS_FILE).open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(step.to_json() + "\n")

    def append_approval(self, approval: ContractApproval) -> None:
        with (self.run_dir / APPROVALS_FILE).open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps(approval.to_dict(), ensure_ascii=False) + "\n")

    def write_final(self, source: str) -> None:
        _write_new(self.run_dir / FINAL_FILE, source.encode("utf-8", errors="surrogatepass"))

    def write_run(self, data: dict[str, object]) -> None:
        text = json.dumps(data, ensure_ascii=False, indent=2, default=str) + "\n"
        _write_new(self.run_dir / RUN_FILE, text.encode("utf-8"))


def read_steps(run_dir: str | PathLike[str]) -> list[dict[str, object]]:
    with (Path(run_dir) / STEPS_FILE).open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


@dataclass(frozen=True)
class Replay:
    """What a run directory says happened, rebuilt from ``steps.jsonl`` without model calls."""

    status: str | None
    steps: tuple[dict[str, object], ...]
    final_sha256: str | None
    final_source: str | None
    model_calls: int
    adopted: tuple[str, ...]  # candidate paths adopted, in order


def replay(run_dir: str | PathLike[str]) -> Replay:
    """Rebuild a run from its records and check that they agree with each other.

    Starts from the input program (repair mode, when its step was adopted), follows the
    adopted candidates in order, checks every candidate file
    against its recorded SHA-256, and compares the result and the call count with
    ``run.json`` and ``final.dfy``. Raises ``ValueError`` on any disagreement.
    """
    directory = Path(run_dir)
    run = json.loads((directory / RUN_FILE).read_text(encoding="utf-8"))
    steps = read_steps(directory)
    inputs = run.get("inputs", {})
    current = current_source = None
    adopted = []
    calls = 0
    for step in steps:
        calls += len(step.get("calls") or ())
        candidate = step.get("candidate")
        if step.get("kind") == "input" and step.get("adopted"):  # repair mode: the input program
            current, current_source = inputs.get("source_sha256"), inputs.get("candidate_text")
            if current_source is None or text_sha256(current_source) != current:
                raise ValueError("the recorded input text does not match its sha256")
        elif candidate is not None:
            data = (directory / candidate).read_bytes()
            if sha256(data).hexdigest() != step.get("candidate_sha256"):
                raise ValueError(f"step {step.get('index')}: {candidate} does not match its sha256")
            if step.get("adopted"):
                current = step["candidate_sha256"]
                current_source = data.decode("utf-8", errors="surrogatepass")
                adopted.append(candidate)
    if current != run.get("final_sha256"):
        raise ValueError("the adopted candidates do not lead to the recorded final program")
    final_path = directory / FINAL_FILE
    if current is not None:
        if not final_path.is_file() or sha256(final_path.read_bytes()).hexdigest() != current:
            raise ValueError(f"{FINAL_FILE} does not match the recorded final program")
    if calls != run.get("totals", {}).get("model_calls"):
        raise ValueError("the steps do not account for every recorded model call")
    return Replay(run.get("status"), tuple(steps), current, current_source, calls, tuple(adopted))
