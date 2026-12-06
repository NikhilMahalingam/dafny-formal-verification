"""Fuzz the trusted local variants listed in the benchmark manifest."""

import json
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from platform import python_version
from time import perf_counter

from .._benchmark_manifest import load_benchmarks
from .._dafny_process import check_timeout, run_dafny
from .compiler import CompilationStatus
from .executor import ExecutionStatus
from .fuzzer import FailureCategory, FuzzingResult, FuzzingStatus, fuzz_program, supports_fuzzing
from .input_generator import GeneratedInputs, InputConfig, generate_inputs


@dataclass(frozen=True)
class FuzzingConfig:
    random_count: int = 100
    seed: int = 42
    include_edge_cases: bool = True
    compilation_timeout: float = 60
    execution_timeout: float = 60

    def __post_init__(self) -> None:
        if type(self.random_count) is not int or self.random_count < 0:
            raise ValueError("random_count must be a nonnegative integer")
        if type(self.seed) is not int or type(self.include_edge_cases) is not bool:
            raise ValueError("Expected an integer seed and a boolean include_edge_cases setting")
        check_timeout(self.compilation_timeout)
        check_timeout(self.execution_timeout)


@dataclass(frozen=True)
class FuzzedVariant:
    benchmark_id: str
    implementation: str
    source_sha256: str | None
    fuzzing: FuzzingResult | None
    unavailable_reason: str | None = None
    source_error: str | None = None


@dataclass(frozen=True)
class FuzzingRun:
    configuration: FuzzingConfig
    inputs: dict[str, GeneratedInputs]
    results: tuple[FuzzedVariant, ...]
    dafny_version: str | None
    dafny_version_error: str | None
    python_version: str
    elapsed_seconds: float
    replayed_inputs: bool


def run_fuzz_benchmarks(
    root: Path, *, benchmark_id: str | None = None, config: FuzzingConfig = FuzzingConfig(),
    replay: dict[str, GeneratedInputs] | None = None,
) -> FuzzingRun:
    """Run the whole manifest or one benchmark's variants with shared inputs."""
    return _run_selected(root, load_benchmarks(root, benchmark_id), config, replay)


def _run_selected(
    root: Path, benchmarks: list[dict], config: FuzzingConfig, replay: dict[str, GeneratedInputs] | None,
) -> FuzzingRun:
    started = perf_counter()
    inputs: dict[str, GeneratedInputs] = {}
    for benchmark in benchmarks:
        benchmark_id = benchmark["id"]
        if not benchmark.get("oracle") or not supports_fuzzing(benchmark_id):
            continue
        if replay is None:
            inputs[benchmark_id] = generate_inputs(
                benchmark_id, random_count=config.random_count, seed=config.seed,
                include_edge_cases=config.include_edge_cases,
            )
        else:
            if benchmark_id not in replay:
                raise ValueError(f"Replay report has no inputs for benchmark {benchmark_id!r}")
            inputs[benchmark_id] = replay[benchmark_id]

    results = tuple(
        _fuzz_variant(root, benchmark["id"], variant["implementation"], config, inputs.get(benchmark["id"]))
        for benchmark in benchmarks for variant in benchmark["variants"]
    )
    probe = run_dafny(["--version"], timeout=10)
    version = probe.stdout.strip() if probe.exit_code == 0 else ""
    version_error = None if version else (
        probe.error or probe.stderr.strip() or "Dafny --version did not return a version"
    )
    return FuzzingRun(
        config, inputs, results, version or None, version_error, python_version(),
        perf_counter() - started, replay is not None,
    )


def _fuzz_variant(
    root: Path, benchmark_id: str, implementation: str, config: FuzzingConfig,
    batch: GeneratedInputs | None,
) -> FuzzedVariant:
    source = root / implementation
    source_hash = None
    source_error = None
    inside_repository = False
    try:
        inside_repository = source.resolve().is_relative_to(root.resolve())
        if not inside_repository:
            raise ValueError("Source is outside the local benchmark repository")
        source_hash = sha256(source.read_bytes()).hexdigest()
    except (OSError, RuntimeError, ValueError) as exc:
        source_error = str(exc)

    if batch is None:
        return FuzzedVariant(
            benchmark_id, implementation, source_hash, None,
            unavailable_reason="No local input generator, execution adapter, or oracle configured",
            source_error=source_error,
        )

    cases = batch.edge_cases + batch.random_cases
    started = perf_counter()
    try:
        if not inside_repository:
            raise ValueError(source_error)
        outcome = fuzz_program(
            source, benchmark_id, test_inputs=cases, compilation_timeout=config.compilation_timeout,
            execution_timeout=config.execution_timeout,
        )
    except Exception as exc:
        outcome = FuzzingResult(
            benchmark_id=benchmark_id, status=FuzzingStatus.EVALUATION_ERROR,
            elapsed_seconds=perf_counter() - started, planned_tests=len(cases),
            invalid_or_unevaluated_tests=len(cases), unexecuted_tests=len(cases),
            error=f"{type(exc).__name__}: {exc}",
        )
    return FuzzedVariant(benchmark_id, implementation, source_hash, outcome, source_error=source_error)


def summarize_fuzzing(results: tuple[FuzzedVariant, ...]) -> dict[str, int | float]:
    outcomes = [row.fuzzing for row in results if row.fuzzing is not None]
    compilations = [outcome.compilation for outcome in outcomes if outcome.compilation is not None]
    failures = [failure for outcome in outcomes for failure in outcome.failures]
    compilation_timeouts = sum(result.status is CompilationStatus.TIMEOUT for result in compilations)
    execution_timeouts = sum(outcome.timeouts for outcome in outcomes)
    execution_tool_errors = sum(
        failure.execution is not None and failure.execution.status is ExecutionStatus.TOOL_ERROR
        for failure in failures
    )
    evaluation_errors = sum(
        failure.category in (FailureCategory.INVALID_INPUT, FailureCategory.ADAPTER_ERROR, FailureCategory.ORACLE_ERROR)
        and (failure.execution is None or failure.execution.status is not ExecutionStatus.TOOL_ERROR)
        for failure in failures
    )
    return {
        "total_variants": len(results),
        "fuzzing_passed": sum(outcome.status is FuzzingStatus.PASSED for outcome in outcomes),
        "behavioral_failures": sum(outcome.incorrect_outputs > 0 for outcome in outcomes),
        "fuzzing_not_evaluated": len(results) - len(outcomes),
        "compilation_errors": sum(result.status is CompilationStatus.COMPILATION_FAILED for result in compilations),
        "execution_errors": sum(outcome.runtime_errors for outcome in outcomes),
        "tool_errors": execution_tool_errors + sum(result.status is CompilationStatus.TOOL_ERROR for result in compilations),
        "evaluation_errors": evaluation_errors + sum(outcome.error is not None for outcome in outcomes),
        "timeouts": compilation_timeouts + execution_timeouts,
        "compilation_timeouts": compilation_timeouts,
        "execution_timeouts": execution_timeouts,
        "total_fuzzing_seconds": sum(outcome.elapsed_seconds for outcome in outcomes),
    }


def fuzzing_report(run: FuzzingRun) -> dict:
    """Include the exact inputs and diagnostics for each case in the report."""
    results = []
    for result in run.results:
        row = asdict(result)
        outcome = result.fuzzing
        row["variant_id"] = Path(result.implementation).stem
        row["fuzzing_status"] = outcome.status if outcome else "NOT_EVALUATED"
        if outcome is not None:
            row["fuzzing"]["failed_tests"] = len(outcome.failures)
            for item, failure in zip(row["fuzzing"]["failures"], outcome.failures, strict=True):
                item.update(actual=failure.actual, elapsed_seconds=failure.elapsed_seconds)
        results.append(row)
    return {
        "schema_version": 1,
        "configuration": asdict(run.configuration),
        "dafny_version": run.dafny_version,
        "dafny_version_error": run.dafny_version_error,
        "python_version": run.python_version,
        "elapsed_seconds": run.elapsed_seconds,
        "replayed_inputs": run.replayed_inputs,
        "inputs": {benchmark_id: asdict(batch) for benchmark_id, batch in run.inputs.items()},
        "summary": summarize_fuzzing(run.results),
        "results": results,
    }


def load_replay(path: Path) -> tuple[dict[str, GeneratedInputs], dict]:
    """Read recorded inputs and settings from a fuzzing or combined report."""
    report = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(report, dict) or report.get("schema_version") != 1:
        raise ValueError("Unsupported benchmark report schema")
    inputs = report.get("inputs")
    configuration = report.get("configuration")
    if not isinstance(inputs, dict) or not isinstance(configuration, dict):
        raise ValueError("Replay report must contain inputs and configuration objects")
    batches = {}
    for benchmark_id, data in inputs.items():
        config = data["config"] | {"integer_range": tuple(data["config"]["integer_range"])}
        if config["benchmark_id"] != benchmark_id:
            raise ValueError(f"Replay input configuration does not match benchmark {benchmark_id!r}")
        batches[benchmark_id] = GeneratedInputs(
            InputConfig(**config), _replay_cases(data["edge_cases"]), _replay_cases(data["random_cases"]),
        )
    return batches, configuration


def _replay_cases(cases: object) -> tuple:
    if not isinstance(cases, list):
        raise ValueError("Replay case batches must be JSON arrays")
    return tuple(tuple(case) if isinstance(case, list) else case for case in cases)


def write_report(report: dict, destination: Path) -> None:
    """Save a new JSON report and preserve any existing file at the destination."""
    payload = json.dumps(report, indent=2, default=str)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("x", encoding="utf-8") as stream:
        stream.write(payload + "\n")
