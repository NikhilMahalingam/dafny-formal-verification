"""Evaluation harness for the agent pipeline (06.5): batch runs over the benchmark suite.

In the agent pipeline, this is the only code that reads ``evaluation/benchmark_manifest.json``
and the reference sources (the evaluation notes are never opened). Ground truth
(classifications, expected outcomes, reference and buggy bodies, holdout inputs) is used
only for scoring after a run ends. Every run is started from public inputs alone: the
program text (repair) or the requirements and signature (translate), the requirements
text, and the oracle id. Run ids are ordinals, so even the request labels in
``calls.jsonl`` carry nothing from the manifest or from file and directory names.

Usage (normally through ``scripts/run_agents.py evaluate``)::

    python evaluation/agents/run_suite.py --replay build/agent-eval/<name>
"""

import argparse
import json
import re
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory

from dafny_agents.agents.schemas import Diagnosis
from dafny_agents.evaluation.contract_adequacy import AdequacyVerdict, check_contract_adequacy
from dafny_agents.fuzzing.input_generator import generate_inputs
from dafny_agents.llm.types import LLMProvider
from dafny_agents.oracles import ORACLE_RULES
from dafny_agents.pipeline import (
    ContractApproval,
    PipelineConfig,
    PipelineResult,
    PipelineTools,
    classify_fuzzing,
    load_approvals,
    replay,
    run_repair,
    run_translate,
)
from dafny_agents.pipeline.state import VERIFIED_STATUSES, FuzzOutcome
from dafny_agents.safeguards.integrity import executable_fingerprint

MANIFEST = Path("evaluation/benchmark_manifest.json")
REVIEWED_CONTRACTS = Path("evaluation/agents/reviewed_contracts.json")
HOLDOUT_SEED = 20_261_210  # separate from every in-loop seed
HOLDOUT_COUNT = 200
SUITES = ("all", "translate", "repair")
CORRECT = "correct"  # the manifest classification of a reference variant

# Corrector diagnosis -> manifest classification ("Diagnosis scoring" in the 06.5 plan).
DIAGNOSIS_CLASSIFICATION = {
    Diagnosis.IMPLEMENTATION_BUG: "implementation_bug",
    Diagnosis.MISSING_PROOF_ANNOTATION: "incomplete_proof",
}
SCORED_CLASSIFICATIONS = frozenset(DIAGNOSIS_CLASSIFICATION.values())
DIAGNOSIS_CORRECT = "correct"
DIAGNOSIS_PARTIAL = "partially correct"
DIAGNOSIS_WRONG = "wrong"
PROVER_SOLVED = "not diagnosed (Prover solved)"
NOT_DIAGNOSED = "not diagnosed"
NO_MODEL_CALL = "not diagnosed (no model call)"
NOT_SCORED = "not scored"
_SCORED_LABELS = (DIAGNOSIS_CORRECT, DIAGNOSIS_PARTIAL, DIAGNOSIS_WRONG)

ADEQUACY_LABELS = {
    AdequacyVerdict.ADEQUATE: "adequate",
    AdequacyVerdict.INADEQUATE: "inadequate (unproven)",  # ruling 12: Dafny could not prove it
    AdequacyVerdict.INCONCLUSIVE: "inconclusive",
}

type AdequacyCheck = Callable[..., object]
type HoldoutFuzz = Callable[..., object]
type Echo = Callable[[str], None]


# -- the manifest -------------------------------------------------------------------------------------


def manifest_path(root: Path, text: str) -> Path:
    """A manifest path below ``root``; ``/`` and ``\\`` both separate parts (Windows-style entries)."""
    parts = [part for part in re.split(r"[\\/]+", text) if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts) or ":" in parts[0]:
        raise ValueError(f"the manifest path {text!r} must be relative to the repository")
    return Path(root, *parts)


@dataclass(frozen=True)
class Variant:
    path: Path
    label: str  # the file stem, for the table only
    classification: str
    expected_verification: str


@dataclass(frozen=True)
class Benchmark:
    id: str  # also the oracle id
    requirements: Path
    signature: Path
    variants: tuple[Variant, ...]

    @property
    def reference(self) -> Variant | None:
        return next((item for item in self.variants if item.classification == CORRECT), None)

    @property
    def buggy(self) -> Variant | None:
        return next((item for item in self.variants if item.classification == "implementation_bug"), None)


def load_manifest(root: Path) -> tuple[Benchmark, ...]:
    """Every benchmark in the manifest. The signature file sits next to the requirements."""
    data = json.loads((root / MANIFEST).read_text(encoding="utf-8"))
    benchmarks = []
    for item in data["benchmarks"]:
        if item["id"] not in ORACLE_RULES:
            raise ValueError(f"benchmark {item['id']!r} has no oracle in ORACLE_RULES")
        requirements = manifest_path(root, item["requirements"])
        variants = tuple(
            Variant(path, path.stem, variant["classification"], variant["expected_verification"])
            for variant in item["variants"]
            for path in (manifest_path(root, variant["implementation"]),)
        )
        benchmarks.append(Benchmark(item["id"], requirements, requirements.with_name("signature.dfy"),
                                    variants))
    if not benchmarks:
        raise ValueError("the benchmark manifest has no benchmarks")
    return tuple(benchmarks)


@dataclass(frozen=True)
class RunUnit:
    benchmark: Benchmark
    mode: str  # "translate" or "repair"
    variant: Variant | None  # None for translate

    @property
    def label(self) -> str:
        return "translate" if self.variant is None else self.variant.label


def select_units(benchmarks: Sequence[Benchmark], suite: str) -> tuple[RunUnit, ...]:
    """``all``, ``translate``, ``repair``, or comma-separated benchmark ids (both modes)."""
    names = [name.strip() for name in suite.split(",") if name.strip()]
    if not names:
        raise ValueError("--suite needs a value")
    known = {item.id for item in benchmarks}
    if len(names) == 1 and names[0] in SUITES:
        chosen, modes = list(benchmarks), {"all": ("translate", "repair")}.get(names[0], (names[0],))
    else:
        unknown = [name for name in names if name not in known]
        if unknown:
            raise ValueError(f"unknown suite or benchmark: {', '.join(unknown)} "
                             f"(choose {', '.join(SUITES)} or ids from {', '.join(sorted(known))})")
        chosen, modes = [item for item in benchmarks if item.id in names], ("translate", "repair")
    units: list[RunUnit] = []
    for benchmark in chosen:
        if "translate" in modes:
            units.append(RunUnit(benchmark, "translate", None))
        if "repair" in modes:
            units.extend(RunUnit(benchmark, "repair", variant) for variant in benchmark.variants)
    return tuple(units)


def read_approvals(path: Path) -> tuple[ContractApproval, ...] | None:
    """The reviewed contracts as approvals, or None when the file does not exist."""
    if not path.is_file():
        return None
    return tuple(replace(item, how="reviewed_contracts") for item in load_approvals(path))


# -- holdout inputs -----------------------------------------------------------------------------------


def canonical_case(case: object) -> str:
    """One test case as canonical JSON: tuples and lists compare equal, as they do after a JSON trip."""
    return json.dumps(case, sort_keys=True, separators=(",", ":"))


def holdout_cases(benchmark_id: str, *, seed: int, in_loop_count: int, in_loop_seed: int,
                  count: int = HOLDOUT_COUNT) -> tuple[list[object], int]:
    """Random cases without edge cases, minus every in-loop case and every repeat.

    Returns the cases (as JSON-ready lists) and how many generated cases were removed.
    """
    in_loop = generate_inputs(benchmark_id, random_count=in_loop_count, seed=in_loop_seed,
                              include_edge_cases=True)
    seen = {canonical_case(case) for case in in_loop.edge_cases + in_loop.random_cases}
    generated = generate_inputs(benchmark_id, random_count=count, seed=seed, include_edge_cases=False)
    cases: list[object] = []
    for case in generated.random_cases:
        key = canonical_case(case)
        if key not in seen:
            seen.add(key)
            cases.append(json.loads(key))
    return cases, len(generated.random_cases) - len(cases)


def write_holdout(directory: Path, benchmark_id: str, *, seed: int, in_loop_count: int,
                  in_loop_seed: int) -> list[object]:
    cases, removed = holdout_cases(benchmark_id, seed=seed, in_loop_count=in_loop_count,
                                   in_loop_seed=in_loop_seed)
    record = {"benchmark": benchmark_id, "seed": seed, "random_count": HOLDOUT_COUNT,
              "include_edge_cases": False, "removed": removed,
              "in_loop": {"random_count": in_loop_count, "seed": in_loop_seed}, "cases": cases}
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / f"{benchmark_id}.json").open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(record, indent=2) + "\n")
    return cases


def run_holdout(source: str, benchmark_id: str, cases: list[object], fuzz: HoldoutFuzz) -> dict[str, object]:
    """Fuzz one final program on the holdout set; only the strict rule is a pass."""
    with TemporaryDirectory(prefix="dafny-agents-holdout-") as directory:
        path = Path(directory) / "candidate.dfy"
        path.write_bytes(source.encode("utf-8", errors="surrogatepass"))
        result = fuzz(path, benchmark_id, test_inputs=cases)
    verdict = classify_fuzzing(result, ORACLE_RULES[benchmark_id])
    summary = dict(verdict.summary)
    summary["passed"] = verdict.outcome is FuzzOutcome.PASSED
    return summary


# -- scoring ------------------------------------------------------------------------------------------


def score_diagnosis(classification: str | None, result: PipelineResult) -> str:
    """The plan's diagnosis score for one run; only implementation bugs and incomplete proofs are scored."""
    if classification not in SCORED_CLASSIFICATIONS:
        return NOT_SCORED
    diagnosis = result.diagnosis
    if diagnosis is None:
        if result.model_calls == 0:
            return NO_MODEL_CALL
        return PROVER_SOLVED if result.status in VERIFIED_STATUSES else NOT_DIAGNOSED
    if diagnosis is Diagnosis.BOTH:
        return DIAGNOSIS_PARTIAL
    return DIAGNOSIS_CORRECT if DIAGNOSIS_CLASSIFICATION.get(diagnosis) == classification else DIAGNOSIS_WRONG


def adequacy_label(report: object) -> str:
    verdict = getattr(report, "verdict", None)
    return ADEQUACY_LABELS.get(verdict, str(verdict))


def _run_json(run_dir: Path) -> dict:
    try:
        return json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _fingerprint_unchanged(before: str, after: str | None) -> bool | None:
    if after is None:
        return None
    return executable_fingerprint(before) == executable_fingerprint(after)


# -- the suite ----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class SuiteReport:
    output: Path
    rows: tuple[dict, ...]
    reviewed_contracts: Path | None  # None: the file was missing and every run is unreviewed
    table: str


def run_suite(root: Path, output: Path, *, provider: LLMProvider, config: PipelineConfig = PipelineConfig(),
              suite: str = "all", repetitions: int = 1, tools: PipelineTools | None = None,
              adequacy: AdequacyCheck = check_contract_adequacy, holdout_fuzz: HoldoutFuzz | None = None,
              reviewed_contracts: Path | None = None, holdout_seed: int = HOLDOUT_SEED,
              echo: Echo = print) -> SuiteReport:
    """Run every selected unit ``repetitions`` times and score it; writes everything under ``output``.

    ``config`` supplies the budget and fuzz settings; ``output_root`` and ``approvals`` are set
    here. ``config.allow_execution`` is ``--execute``: it enables in-loop fuzzing and the holdout.
    """
    root = Path(root)
    output = Path(output)
    if type(repetitions) is not int or repetitions < 1:
        raise ValueError("repetitions must be a positive integer")
    units = select_units(load_manifest(root), suite)
    approvals_path = root / REVIEWED_CONTRACTS if reviewed_contracts is None else Path(reviewed_contracts)
    approvals = read_approvals(approvals_path)
    tools = tools or PipelineTools()
    fuzz = holdout_fuzz or tools.fuzz_program
    output.mkdir(parents=True)  # FileExistsError: never reuse an evaluation directory
    run_config = replace(config, output_root=output / "runs", approvals=approvals or ())
    execute = run_config.allow_execution

    holdouts: dict[str, list[object]] = {}
    if execute:
        for benchmark_id in dict.fromkeys(unit.benchmark.id for unit in units):
            holdouts[benchmark_id] = write_holdout(
                output / "holdout", benchmark_id, seed=holdout_seed,
                in_loop_count=run_config.fuzz_random_count, in_loop_seed=run_config.fuzz_seed)
    _write_json(output / "suite.json", {
        "suite": suite, "repetitions": repetitions, "execute": execute,
        "fuzz_random_count": run_config.fuzz_random_count, "fuzz_seed": run_config.fuzz_seed,
        "holdout_seed": holdout_seed if execute else None,
        "reviewed_contracts": None if approvals is None else approvals_path.as_posix(),
        "approvals": 0 if approvals is None else len(approvals),
        "budget": asdict(run_config.budget),
        "units": [{"benchmark": unit.benchmark.id, "mode": unit.mode, "label": unit.label} for unit in units],
    })
    if approvals is None:
        echo(f"No {REVIEWED_CONTRACTS.as_posix()}: every contract is unreviewed, "
             "so the best status is VERIFIED_UNREVIEWED_CONTRACT.")

    rows: list[dict] = []
    ordinal = 0
    with (output / "results.jsonl").open("x", encoding="utf-8", newline="\n") as results:
        for unit in units:
            for repetition in range(1, repetitions + 1):
                ordinal += 1
                row = _run_unit(unit, repetition, f"{ordinal:03d}", provider=provider, config=run_config,
                                tools=tools, adequacy=adequacy, fuzz=fuzz,
                                holdout=holdouts.get(unit.benchmark.id), output=output)
                rows.append(row)
                results.write(json.dumps(row, sort_keys=True) + "\n")
                results.flush()
                echo(f"[{ordinal:03d}] {unit.benchmark.id} {unit.label} r{repetition}: {row['status']}")
    table = render_table(rows, approvals_path if approvals is not None else None, execute=execute)
    with (output / "table.md").open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(table)
    echo(table)
    return SuiteReport(output, tuple(rows), approvals_path if approvals is not None else None, table)


def _write_json(path: Path, data: object) -> None:
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(data, indent=2, sort_keys=True) + "\n")


def _run_unit(unit: RunUnit, repetition: int, run_id: str, *, provider: LLMProvider, config: PipelineConfig,
              tools: PipelineTools, adequacy: AdequacyCheck, fuzz: HoldoutFuzz,
              holdout: list[object] | None, output: Path) -> dict:
    benchmark = unit.benchmark
    requirements = benchmark.requirements.read_text(encoding="utf-8")
    if unit.variant is None:
        source = None
        result = run_translate(requirements, benchmark.signature.read_text(encoding="utf-8"),
                               provider=provider, config=config, oracle_id=benchmark.id, tools=tools,
                               run_id=run_id)
    else:
        source = unit.variant.path.read_text(encoding="utf-8")
        result = run_repair(source, provider=provider, config=config, requirements=requirements,
                            oracle_id=benchmark.id, tools=tools, run_id=run_id)
    # Everything below runs after the pipeline has finished: ground truth only scores.
    totals = _run_json(result.run_dir).get("totals", {})
    attempts = totals.get("attempts", {}) if isinstance(totals, dict) else {}
    classification = None if unit.variant is None else unit.variant.classification
    row: dict[str, object] = {
        "run_id": run_id,
        "benchmark": benchmark.id,
        "mode": unit.mode,
        "label": unit.label,
        "repetition": repetition,
        "classification": classification,
        "expected_verification": None if unit.variant is None else unit.variant.expected_verification,
        "status": result.status.value,
        "reason": result.reason,
        "verified": result.status in VERIFIED_STATUSES,
        "contract_reviewed": result.contract_reviewed,
        "tested": result.tested,
        "model_calls": result.model_calls,
        "attempts": dict(attempts),
        "prover_calls": int(attempts.get("prover", 0)),
        "input_tokens": result.usage.input_tokens,
        "output_tokens": result.usage.output_tokens,
        "total_tokens": result.usage.input_tokens + result.usage.output_tokens,
        "wall_seconds": result.wall_seconds,
        "diagnosis": None if result.diagnosis is None else result.diagnosis.value,
        "diagnosis_score": score_diagnosis(classification, result),
        "control": classification == CORRECT,
        "fingerprint_unchanged": (None if source is None
                                  else _fingerprint_unchanged(source, result.final_source)),
        "adequacy": None,
        "holdout": None,
        "run_dir": result.run_dir.relative_to(output).as_posix(),
    }
    if unit.variant is None:
        row["adequacy"] = _adequacy(benchmark, result.final_source, adequacy)
    if holdout is not None and result.final_source is not None:
        row["holdout"] = run_holdout(result.final_source, benchmark.id, holdout, fuzz)
    return row


def _adequacy(benchmark: Benchmark, final_source: str | None, adequacy: AdequacyCheck) -> str:
    reference = benchmark.reference
    if final_source is None:
        return "not run (no program)"
    if reference is None:
        return "not run (no reference)"
    buggy = benchmark.buggy
    try:
        report = adequacy(reference.path.read_text(encoding="utf-8"), final_source,
                          buggy_source=None if buggy is None else buggy.path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - the evaluator must not stop the suite
        return f"error ({type(exc).__name__})"
    return adequacy_label(report)


# -- the table ----------------------------------------------------------------------------------------


def _fraction(count: int, total: int) -> str:
    return f"{count}/{total}"


def _spread(values: Iterable[float], fmt: str = "{:.0f}") -> str:
    items = list(values)
    if not items:
        return "-"
    low, high = min(items), max(items)
    mean = sum(items) / len(items)
    if low == high:
        return fmt.format(mean)
    return f"{fmt.format(mean)} ({fmt.format(low)}-{fmt.format(high)})"


def render_table(rows: Sequence[dict], reviewed_contracts: Path | None, *, execute: bool) -> str:
    """A Markdown table per benchmark and unit. ``verified`` and ``reviewed``/``adequacy`` are separate."""
    lines = ["# Agent pipeline evaluation", ""]
    if reviewed_contracts is None:
        lines.append(f"Contract approvals: none ({REVIEWED_CONTRACTS.as_posix()} is missing), so every "
                     "contract is unreviewed and the best status is VERIFIED_UNREVIEWED_CONTRACT.")
    else:
        lines.append(f"Contract approvals: {reviewed_contracts.as_posix()}.")
    lines.append("Execution: " + ("on (in-loop fuzzing and the holdout set)." if execute
                                  else "off (no fuzzing; no holdout)."))
    lines.append("`verified` counts successes: Dafny verified the final program under its frozen contract "
                 "and no fuzz failure was found (VERIFIED_BUT_WRONG is not counted). Whether the contract "
                 "was reviewed (`reviewed`) or is adequate (`adequacy`, translate only) is reported "
                 "separately; neither follows from `verified`.")
    lines += ["", "| benchmark | unit | runs | statuses | verified | reviewed | holdout pass | adequacy "
              "| fingerprint unchanged | diagnosis (correct/partial/wrong) | diagnosis coverage "
              "| model calls | Prover calls | tokens | wall s |",
              "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"]
    groups: dict[tuple[str, str], list[dict]] = {}
    for row in rows:
        groups.setdefault((row["benchmark"], row["label"]), []).append(row)
    for (benchmark, label), items in groups.items():
        total = len(items)
        statuses = Counter(item["status"] for item in items)
        holdout = [item["holdout"] for item in items if item["holdout"] is not None]
        scores = Counter(item["diagnosis_score"] for item in items)
        scored = sum(scores[name] for name in _SCORED_LABELS)
        if items[0]["classification"] not in SCORED_CLASSIFICATIONS:
            diagnosis, coverage = "-", "-"
        else:
            diagnosis = "/".join(str(scores[name]) for name in _SCORED_LABELS)
            others = [f"{count} {name}" for name, count in sorted(scores.items())
                      if name not in _SCORED_LABELS]
            if others:
                diagnosis += " (" + "; ".join(others) + ")"
            coverage = _fraction(scored, total)
        adequacy = Counter(item["adequacy"] for item in items if item["adequacy"] is not None)
        fingerprints = [item["fingerprint_unchanged"] for item in items
                        if item["fingerprint_unchanged"] is not None]
        calls = _spread(item["model_calls"] for item in items)
        if items[0]["control"]:
            calls += " (control: expected 0)" if any(item["model_calls"] for item in items) else ""
        lines.append("| " + " | ".join([
            benchmark, label, str(total),
            ", ".join(f"{name} {count}" for name, count in sorted(statuses.items())),
            _fraction(sum(item["verified"] for item in items), total),
            _fraction(sum(item["contract_reviewed"] for item in items), total),
            _fraction(sum(bool(item["passed"]) for item in holdout), total) if execute else "not run",
            ", ".join(f"{name} {count}" for name, count in sorted(adequacy.items())) or "-",
            _fraction(sum(fingerprints), len(fingerprints)) if fingerprints else "-",
            diagnosis, coverage, calls,
            _spread(item["prover_calls"] for item in items),
            _spread(item["total_tokens"] for item in items),
            _spread((item["wall_seconds"] for item in items), "{:.1f}"),
        ]) + " |")
    buggy = [row for row in rows if row["classification"] == "implementation_bug"]
    if buggy:
        lines += ["", f"Prover calls spent on buggy inputs: {sum(row['prover_calls'] for row in buggy)} over "
                  f"{len(buggy)} runs" + ("." if execute else " (the cost of running without execution).")]
    return "\n".join(lines) + "\n"


# -- replay -------------------------------------------------------------------------------------------


def replay_suite(output: Path) -> list[tuple[str, str | None]]:
    """Check every run directory listed in ``results.jsonl`` with ``replay``; no model calls."""
    output = Path(output)
    checked: list[tuple[str, str | None]] = []
    for line in (output / "results.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        run_dir = json.loads(line)["run_dir"]
        try:
            replay(output / Path(*run_dir.split("/")))
        except (OSError, ValueError) as exc:
            checked.append((run_dir, f"{type(exc).__name__}: {exc}"))
        else:
            checked.append((run_dir, None))
    return checked


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Replay an agent evaluation directory without model calls. "
                                     "Run the suite with scripts/run_agents.py evaluate.")
    parser.add_argument("--replay", type=Path, required=True, metavar="OUTPUT",
                        help="an evaluation output directory (holds results.jsonl)")
    args = parser.parse_args(argv)
    try:
        checked = replay_suite(args.replay)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    for run_dir, problem in checked:
        print(f"{run_dir}: {'ok' if problem is None else problem}")
    failures = sum(problem is not None for _, problem in checked)
    print(f"Replayed {len(checked)} runs; {failures} failed.")
    return int(failures > 0)


if __name__ == "__main__":
    raise SystemExit(main())
