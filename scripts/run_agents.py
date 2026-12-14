"""Run the agent pipeline: translate requirements, repair a program, or evaluate the benchmark suite.

The LLM settings come from LLM_* variables, then from .env for any that are unset. The key is
read only to build the provider and is never printed or written. Programs run only with
--execute. Every run writes a record directory (run.json, steps.jsonl, calls.jsonl, ...).
"""

import argparse
import importlib.util
import sys
from collections.abc import Callable
from dataclasses import replace
from getpass import getuser
from pathlib import Path
from types import ModuleType

from dafny_agents.agents.prompting import render_contract
from dafny_agents.llm import OpenAICompatibleProvider, ProviderError, load_settings, resolve_api_key
from dafny_agents.llm.types import LLMProvider
from dafny_agents.oracles import ORACLE_RULES
from dafny_agents.pipeline import (
    Budget,
    PipelineConfig,
    PipelineResult,
    PipelineTools,
    ReviewDecision,
    load_approvals,
    run_repair,
    run_translate,
)
from dafny_agents.pipeline.review import Reviewer
from dafny_agents.pipeline.state import VERIFIED_STATUSES
from dafny_agents.safeguards.specification import FrozenSpecification

ROOT = Path(__file__).resolve().parents[1]
RUN_SUITE = ROOT / "evaluation" / "agents" / "run_suite.py"
BUDGET_OPTIONS = {  # option dest -> Budget field
    "max_model_calls": int, "max_total_tokens": int, "max_wall_seconds": float,
    "prover_attempts": int, "corrector_attempts": int, "translator_attempts": int,
}

type ProviderFactory = Callable[[Path], LLMProvider]
type Read = Callable[[str], str]


def load_run_suite(path: Path = RUN_SUITE) -> ModuleType:
    """Import ``evaluation/agents/run_suite.py`` by path (the evaluation directory is not a package)."""
    name = "dafny_agents_run_suite"
    if name in sys.modules:
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses look their module up while the class is built
    try:
        spec.loader.exec_module(module)
    except BaseException:
        del sys.modules[name]
        raise
    return module


def build_provider(env_file: Path) -> LLMProvider:
    """The bare provider; the pipeline wraps it in ``RecordingProvider`` itself (ruling 5)."""
    settings = load_settings(dotenv=env_file)
    return OpenAICompatibleProvider(settings, api_key=resolve_api_key(settings, dotenv=env_file))


def tty_reviewer(name: str, *, read: Read = input, write: Callable[[str], None] = print) -> Reviewer:
    """``--approve-spec``: show the frozen contract exactly as frozen and ask y/N plus a comment."""
    def review(frozen: FrozenSpecification) -> ReviewDecision:
        write(render_contract(frozen))
        write(f"Contract sha256: {frozen.sha256}")
        try:
            answer = read("Approve this contract? [y/N] ")
        except EOFError:  # a closed terminal is a decline
            answer = ""
        try:
            comment = read("Comment (optional, shown to the model if you decline): ")
        except EOFError:
            comment = ""
        return ReviewDecision(answer.strip().lower() in ("y", "yes"), name, comment.strip() or None)
    return review


def _default_reviewer() -> str:
    try:
        return getuser() or "cli-reviewer"
    except (KeyError, OSError):
        return "cli-reviewer"


def _add_run_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--execute", action="store_true",
                        help="compile and run candidate programs against the oracle (fuzzing)")
    parser.add_argument("--fuzz-cases", type=int, default=100, metavar="N",
                        help="random fuzz cases per program, besides edge cases (default: 100)")
    parser.add_argument("--fuzz-seed", type=int, default=42, metavar="N", help="fuzz seed (default: 42)")
    parser.add_argument("--prover-hints", action="store_true", help="give the Prover diagnostic hints")
    parser.add_argument("--max-output-tokens", type=int, metavar="N",
                        help="output token limit per model call (default: LLM_MAX_OUTPUT_TOKENS)")
    parser.add_argument("--env-file", type=Path, default=Path(".env"), metavar="PATH",
                        help="optional .env file read for unset LLM_* variables (default: .env)")
    budget = parser.add_argument_group("budget overrides (defaults from the 06.5 plan)")
    for dest, kind in BUDGET_OPTIONS.items():
        budget.add_argument("--" + dest.replace("_", "-"), dest=dest, type=kind, metavar="N")


def _add_review_options(parser: argparse.ArgumentParser) -> None:
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--approve-spec", action="store_true",
                       help="show the frozen contract and ask for approval (needs a terminal)")
    group.add_argument("--approvals", type=Path, metavar="FILE",
                       help="reusable approvals: a json list or json lines of "
                       "{sha256, reviewer, timestamp, how}")
    parser.add_argument("--reviewer", default=None, metavar="NAME",
                        help="name recorded with an --approve-spec answer (default: the login name)")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)

    translate = commands.add_parser("translate", help="requirements and a signature to a verified program")
    translate.add_argument("--requirements", type=Path, required=True, metavar="PATH")
    translate.add_argument("--signature", type=Path, required=True, metavar="PATH")
    translate.add_argument("--oracle", choices=sorted(ORACLE_RULES), help="oracle for --execute")
    translate.add_argument("--output", type=Path, default=Path("build/agent-runs"), metavar="DIR",
                           help="where run directories go (default: build/agent-runs)")
    _add_review_options(translate)
    _add_run_options(translate)

    repair = commands.add_parser("repair", help="repair a program under its own frozen contract")
    repair.add_argument("program", type=Path, help="the Dafny program to repair")
    repair.add_argument("--requirements", type=Path, metavar="PATH", help="optional requirements text")
    repair.add_argument("--oracle", choices=sorted(ORACLE_RULES), help="oracle for --execute")
    repair.add_argument("--output", type=Path, default=Path("build/agent-runs"), metavar="DIR",
                        help="where run directories go (default: build/agent-runs)")
    _add_review_options(repair)
    _add_run_options(repair)

    evaluate = commands.add_parser("evaluate", help="batch runs over the benchmark suite, scored")
    evaluate.add_argument("--suite", default="all",
                          help="all, translate, repair, or comma-separated benchmark ids (default: all)")
    evaluate.add_argument("--repetitions", type=int, default=1, metavar="N",
                          help="runs per unit (default: 1)")
    evaluate.add_argument("--output", type=Path, required=True, metavar="DIR",
                          help="a new directory, e.g. build/agent-eval/<name>")
    evaluate.add_argument("--holdout-seed", type=int, default=None, metavar="N",
                          help="seed of the holdout inputs (default: the harness's fixed seed)")
    _add_run_options(evaluate)
    return parser


def _config(args: argparse.Namespace, output_root: Path) -> PipelineConfig:
    overrides = {dest: getattr(args, dest) for dest in BUDGET_OPTIONS if getattr(args, dest) is not None}
    return PipelineConfig(
        budget=replace(Budget(), **overrides), allow_execution=args.execute,
        fuzz_random_count=args.fuzz_cases, fuzz_seed=args.fuzz_seed, output_root=output_root,
        prover_hints=args.prover_hints, max_output_tokens=args.max_output_tokens,
    )


def _read(parser: argparse.ArgumentParser, path: Path | None) -> str | None:
    if path is None:
        return None
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        parser.error(f"cannot read {path}: {exc}")


def _print_result(result: PipelineResult) -> None:
    print(f"Status: {result.status.value}" + (f" ({result.reason})" if result.reason else ""))
    print(f"Contract reviewed: {'yes' if result.contract_reviewed else 'no'}; "
          f"tested: {'yes' if result.tested else 'no'}")
    print(f"Model calls: {result.model_calls}; attempts: {result.attempts}; "
          f"tokens: {result.usage.input_tokens} in, {result.usage.output_tokens} out; "
          f"wall: {result.wall_seconds:.1f} s")
    if result.diagnosis is not None:
        print(f"Corrector diagnosis: {result.diagnosis.value}")
    print(f"Run directory: {result.run_dir}")
    if result.final_source is not None:
        print(f"Final program: {result.run_dir / 'final.dfy'}")


def main(argv: list[str] | None = None, *, provider_factory: ProviderFactory = build_provider,
         tools: PipelineTools | None = None, isatty: Callable[[], bool] | None = None, read: Read = input,
         root: Path = ROOT, adequacy: Callable[..., object] | None = None) -> int:
    """Parse, check usage, build the provider, run. Keyword arguments exist for tests."""
    parser = build_parser()
    args = parser.parse_args(argv)
    # Usage errors come first: before settings, the key, the provider or any run directory.
    if getattr(args, "approve_spec", False) and not (isatty or sys.stdin.isatty)():
        parser.error("--approve-spec needs an interactive terminal; use --approvals FILE instead")
    if args.execute and args.command != "evaluate" and args.oracle is None:
        parser.error("--execute needs --oracle")
    if args.command == "evaluate":
        if args.output.exists():
            parser.error(f"{args.output} already exists; evaluation directories are never reused")
        if args.repetitions < 1:
            parser.error("--repetitions must be at least 1")
    try:
        config = _config(args, args.output)
    except (TypeError, ValueError) as exc:
        parser.error(str(exc))
    if args.command != "evaluate":
        if args.approvals is not None:
            try:
                config = replace(config, approvals=load_approvals(args.approvals))
            except (OSError, ValueError) as exc:
                parser.error(f"cannot read approvals from {args.approvals}: {exc}")
        if args.approve_spec:
            config = replace(config, reviewer=tty_reviewer(args.reviewer or _default_reviewer(), read=read))
    texts = {}
    if args.command == "translate":
        texts = {"requirements": _read(parser, args.requirements), "signature": _read(parser, args.signature)}
    elif args.command == "repair":
        texts = {"source": _read(parser, args.program), "requirements": _read(parser, args.requirements)}
    suite = None
    if args.command == "evaluate":
        suite = load_run_suite()
        try:
            suite.select_units(suite.load_manifest(root), args.suite)
        except (OSError, KeyError, ValueError) as exc:
            parser.error(f"cannot select the suite: {exc}")

    try:
        provider = provider_factory(args.env_file)
    except ProviderError as exc:  # names the variable, never its value
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    try:
        if args.command == "translate":
            result = run_translate(texts["requirements"], texts["signature"], provider=provider,
                                   config=config, oracle_id=args.oracle, tools=tools)
        elif args.command == "repair":
            result = run_repair(texts["source"], provider=provider, config=config,
                                requirements=texts["requirements"], oracle_id=args.oracle, tools=tools)
        else:
            options: dict[str, object] = {}
            if adequacy is not None:
                options["adequacy"] = adequacy
            if args.holdout_seed is not None:
                options["holdout_seed"] = args.holdout_seed
            suite.run_suite(root, args.output, provider=provider, config=config, suite=args.suite,
                            repetitions=args.repetitions, tools=tools, **options)
            return 0
    except ValueError as exc:  # e.g. empty input, unknown suite
        parser.error(str(exc))
    _print_result(result)
    return 0 if result.status in VERIFIED_STATUSES else 1


if __name__ == "__main__":
    raise SystemExit(main())
