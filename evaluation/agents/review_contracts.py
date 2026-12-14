"""Review the benchmark contracts and write ``evaluation/agents/reviewed_contracts.json`` (06.5).

Run it yourself, in a terminal: it freezes each benchmark's reference contract (and any variant
whose contract freezes differently), prints it exactly as frozen, and asks y/N. Approved
contracts are written as ``{sha256, reviewer, timestamp, how}`` records, which the evaluation
harness turns into approvals. It never overwrites the file unless you pass ``--force``.
Freezing needs Dafny on PATH.
"""

import argparse
import importlib.util
import json
import sys
from collections.abc import Callable
from datetime import UTC, datetime
from getpass import getuser
from pathlib import Path
from types import ModuleType

from dafny_agents.agents.prompting import render_contract
from dafny_agents.safeguards.specification import (
    FrozenSpecification,
    SpecificationError,
    freeze_specification,
)

ROOT = Path(__file__).resolve().parents[2]
HOW = "reviewed_contracts"


def _run_suite() -> ModuleType:
    """The harness module, which owns the manifest reader."""
    name = "dafny_agents_run_suite"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, Path(__file__).with_name("run_suite.py"))
        if spec is None or spec.loader is None:
            raise ImportError("cannot load run_suite.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            del sys.modules[name]
            raise
    return sys.modules[name]


def contracts_to_review(root: Path, freeze: Callable[[str], FrozenSpecification]
                        ) -> list[tuple[str, list[str], FrozenSpecification]]:
    """``(benchmark id, variant labels, frozen contract)`` per distinct contract, reference first."""
    suite = _run_suite()
    found: list[tuple[str, list[str], FrozenSpecification]] = []
    for benchmark in suite.load_manifest(root):
        variants = sorted(benchmark.variants, key=lambda item: item.classification != suite.CORRECT)
        by_hash: dict[str, tuple[str, list[str], FrozenSpecification]] = {}
        for variant in variants:
            frozen = freeze(variant.path.read_text(encoding="utf-8"))
            if frozen.sha256 not in by_hash:
                by_hash[frozen.sha256] = (benchmark.id, [], frozen)
                found.append(by_hash[frozen.sha256])
            by_hash[frozen.sha256][1].append(variant.label)
    return found


def main(argv: list[str] | None = None, *, root: Path = ROOT, isatty: Callable[[], bool] | None = None,
         read: Callable[[str], str] = input,
         freeze: Callable[[str], FrozenSpecification] = freeze_specification,
         now: Callable[[], datetime] = lambda: datetime.now(UTC)) -> int:
    """Ask about each distinct benchmark contract; keyword arguments exist for tests."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--reviewer", default=None, metavar="NAME",
                        help="the name recorded with each approval (default: the login name)")
    parser.add_argument("--output", type=Path, default=None, metavar="PATH",
                        help="where to write (default: evaluation/agents/reviewed_contracts.json)")
    parser.add_argument("--force", action="store_true", help="replace an existing file")
    args = parser.parse_args(argv)
    if not (isatty or sys.stdin.isatty)():
        parser.error("this tool needs an interactive terminal: a person must read each contract")
    suite = _run_suite()
    output = args.output if args.output is not None else root / suite.REVIEWED_CONTRACTS
    if output.exists() and not args.force:
        parser.error(f"{output} already exists; pass --force to replace it")
    reviewer = args.reviewer
    if reviewer is None:
        try:
            reviewer = getuser()
        except (KeyError, OSError):
            reviewer = ""
    if not reviewer.strip():
        parser.error("pass --reviewer NAME")
    try:
        contracts = contracts_to_review(root, freeze)
    except (OSError, KeyError, ValueError, SpecificationError) as exc:
        parser.error(f"cannot freeze the benchmark contracts: {exc}")

    approvals: list[dict[str, str]] = []
    for benchmark_id, labels, frozen in contracts:
        print(f"\n== {benchmark_id} ({', '.join(labels)}) ==")
        print(render_contract(frozen))
        print(f"Contract sha256: {frozen.sha256}")
        try:
            answer = read("Approve this contract? [y/N] ")
        except EOFError:
            answer = ""
        if answer.strip().lower() in ("y", "yes"):
            approvals.append({"sha256": frozen.sha256, "reviewer": reviewer.strip(),
                              "timestamp": now().isoformat(), "how": HOW})
    if not approvals:
        print("\nNothing approved; nothing written.")
        return 1
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w" if args.force else "x", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(approvals, indent=2) + "\n")
    print(f"\nWrote {len(approvals)} of {len(contracts)} contracts to {output}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
