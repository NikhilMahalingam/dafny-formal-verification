"""Run one local benchmark or ask a model for a solution."""

import argparse
import os
import shutil
from pathlib import Path

from dotenv import load_dotenv

from dafny_agents.llm import generate, load_profiles
from dafny_agents.pipeline import check, load_suite, run


def options(parser):
    parser.add_argument("--dafnybench", nargs="?", type=Path, const=Path("build/dafnybench.jsonl"),
                        help="use prepared DafnyBench cases, optionally specifying the JSONL path")
    parser.add_argument("--profiles", type=Path, default=Path("models.json"))
    parser.add_argument("--attempts", type=int, choices=range(1, 11), default=3)
    parser.add_argument("--execute", action="store_true",
                        help="run candidate code without a sandbox and check oracle results")
    parser.add_argument("--cases", type=int, default=10, help="random cases in addition to edge cases")
    parser.add_argument("--seed", type=int, default=42)


def check_environment(parser):
    if shutil.which("dafny"):
        return

    local = Path(__file__).resolve().parent / "build" / "dafny411" / "dafny"
    if not shutil.which("dafny", path=str(local)):
        parser.error("Install Dafny 4.11.0 on PATH or extract it to build/dafny411/dafny.")
    #Only this command and its child processes need the local installation.
    os.environ["PATH"] = str(local) + os.pathsep + os.environ.get("PATH", "")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["check", "translate", "repair"])
    parser.add_argument("benchmark")
    parser.add_argument("--variant", choices=["verified", "buggy", "incomplete"])
    parser.add_argument("--model", help="profile name in models.json")
    options(parser)
    args = parser.parse_args()
    if args.cases < 0:
        parser.error("Cases must be nonnegative")
    if args.action == "translate" and args.variant:
        parser.error("Translation starts from the requirements and fixed header")
    check_environment(parser)
    variant = {"check": "verified", "translate": "translate", "repair": "buggy"}[args.action]
    settings = dict(execute=args.execute, count=args.cases, seed=args.seed)
    try:
        problem, = load_suite(args.dafnybench, args.variant or variant, args.benchmark, execute=args.execute)
        if args.action == "check":
            attempts = [check(problem, problem.initial, "input", **settings)]
        else:
            if not args.model:
                parser.error("Choose a --model profile")
            if args.variant == "verified":
                parser.error("Select a buggy or incomplete variant for repair")
            load_dotenv()
            profile = load_profiles(args.profiles, [args.model])[args.model]
            attempts = run(problem, lambda prompt: generate(profile, prompt), args.attempts, **settings)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))

    for i, attempt in enumerate(attempts, 1):
        print(f"{i}. {attempt.role}  {attempt.status}  tests={attempt.tests}")
        if attempt.feedback:
            print(attempt.feedback)
    if args.action != "check":
        print(attempts[-1].source)
    return 0 if attempts[-1].success else 1


if __name__ == "__main__":
    raise SystemExit(main())
