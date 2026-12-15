"""Compare independent attempts with feedback-guided repair for each model."""

import argparse
import json
from dataclasses import asdict
from pathlib import Path

from dotenv import load_dotenv

from main import options, check_environment
from dafny_agents.llm import generate, load_profiles
from dafny_agents.pipeline import load_suite, propose, run


def compare(problem, ask, limit, *, guided_first=False, **settings):
    #Share the first answer. Both arms can spend up to limit calls including this answer.
    first = propose(problem, ask, **settings)
    arms = {}
    for guided in (guided_first, not guided_first):
        name = "guided" if guided else "independent"
        attempts = run(problem, ask, limit, guided=guided, first=first, **settings)
        arms[name] = attempts
    return {
        "first": first.success,
        "independent": arms["independent"][-1].success,
        "guided": arms["guided"][-1].success,
        "complete": all(not a[-1].error for a in arms.values()),
        "calls": sum(len(a) for a in arms.values()) - 1,
        "attempts": {name: [asdict(a) for a in attempts] for name, attempts in arms.items()},
    }


def summary(rows):
    pairs = [r for r in rows if r["complete"]]
    n = len(pairs)
    scores = {key: sum(r[key] for r in pairs) for key in ("first", "independent", "guided")}
    delta = (scores["guided"] - scores["independent"]) / n if n else None
    return dict(scores, pairs=n, errors=len(rows) - n, delta=delta,
                wins=sum(r["guided"] and not r["independent"] for r in pairs),
                losses=sum(r["independent"] and not r["guided"] for r in pairs))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--models", nargs="+", required=True)
    parser.add_argument("--benchmark")
    parser.add_argument("--limit", type=int, help="maximum number of problems per model")
    parser.add_argument("--task", choices=["translate", "buggy", "incomplete"], default="translate")
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--output", type=Path, required=True, help="new JSONL report path")
    options(parser)
    args = parser.parse_args()
    if args.repeats < 1 or args.cases < 0:
        parser.error("Use positive repeats and nonnegative cases")
    if args.limit is not None and args.limit < 1:
        parser.error("Use a positive limit")
    check_environment(parser)
    load_dotenv()
    try:
        profiles = load_profiles(args.profiles, args.models)
        problems = load_suite(args.dafnybench, args.task, args.benchmark, execute=args.execute)
        problems = problems[:args.limit]
        args.output.parent.mkdir(parents=True, exist_ok=True)
        stream = args.output.open("x", encoding="utf-8")
    except (ValueError, OSError) as exc:
        parser.error(str(exc))

    maximum = len(problems) * len(profiles) * args.repeats * (2 * args.attempts - 1)
    print(f"Up to {maximum} model calls. Writing {args.output}", flush=True)
    results = {name: [] for name in profiles}
    with stream:
        for repeat in range(args.repeats):
            for index, problem in enumerate(problems):
                for name, profile in profiles.items():
                    settings = dict(execute=args.execute, count=args.cases, seed=args.seed + repeat)
                    row = compare(problem, lambda prompt: generate(profile, prompt), args.attempts,
                                  guided_first=bool((index + repeat) % 2), **settings)
                    row.update(suite="dafnybench" if args.dafnybench else "local", test_id=problem.test_id,
                               profile=name, model=profile["model"], task=args.task, benchmark=problem.name,
                               repeat=repeat + 1, limit=args.attempts, settings=settings)
                    print(json.dumps(row), file=stream, flush=True)
                    results[name].append(row)
                    print(name, problem.name, repeat + 1, "calls", row["calls"],
                          *(row["attempts"][arm][-1]["status"] for arm in ("independent", "guided")), flush=True)

    print("\nmodel  pairs  first  independent  guided  gain(pp)  wins  losses  errors")
    for name, rows in results.items():
        s = summary(rows)
        gain = f"{100 * s['delta']:+.1f}" if s["pairs"] else "n/a"
        print(name, s["pairs"], s["first"], s["independent"], s["guided"], gain,
              s["wins"], s["losses"], s["errors"], sep="  ")
    return int(any(not row["complete"] for rows in results.values() for row in rows))


if __name__ == "__main__":
    raise SystemExit(main())
