"""Filter local DafnyBench pairs using the same verifier as the model experiments."""

import argparse
import json
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from urllib.request import urlopen

from main import check_environment
from dafny_agents.pipeline import Problem, check
from dafny_agents.safeguards import check_integrity, executable_fingerprint, validate_body


REVISION = "0cd28feed9cd0179b07fdb9d002f8c39063658e4"
URL = f"https://raw.githubusercontent.com/sun-wendy/DafnyBench/{REVISION}/DafnyBench/test.json"
DIGEST = "a6b7a48465a4ba814a60b84f23a07f228c949ac510a4914004b96cb9ebe47261"


#Only mutate known sources. The Python oracles assume these exact preconditions.
MUTATIONS = {
    "Clover_cal_sum": ("dda02ef79584e949f3b5", "s := s + n;", "s := s + 1;"),
    "Clover_integer_square_root": ("4547f975940005cffd2c", "(r+1)<=N", "(r+1)<N"),
    "Clover_min_array": ("7962c492ae5c24a749c7", "if r>a[i]", "if r<a[i]"),
    "Clover_max_array": ("9f6f2584f101d09744d9", "index < a.Length)", "index < a.Length - 1)"),
    "Clover_binary_search": ("50c149604b1be08d50db", "if a[mid] < key", "if a[mid] <= key"),
    "Clover_find": ("4a41ff65beffc3c9d2f6", "index := -1;", "index := 0;"),
}


def pair(record):
    original = record["ground_truth"].strip()
    stripped = record["hints_removed"].strip()
    header, brace, _ = original.partition("{")
    contract = header.rstrip()
    if not brace or not re.match(r"method\s+[A-Za-z]\w*\s*\(", contract) or "ensures" not in contract:
        return None
    if not stripped.startswith(contract) or stripped == original:
        return None
    for source in (original, stripped):
        try:
            validate_body(source[len(contract):])
            check_integrity(source)
        except ValueError:
            return None
    if executable_fingerprint(original) != executable_fingerprint(stripped):
        return None
    return dict(name=Path(record["test_file"]).stem, test_id=record["test_ID"],
                contract=contract, verified=original, incomplete=stripped,
                sha256=sha256(original.encode()).hexdigest())


def validate(row, execute):
    problem = Problem(row["name"], "", row["contract"])

    def assess(source, run=False):
        return check(problem, source, "input", execute=run, count=0, seed=42)

    original = assess(row["verified"])
    if not original.success:
        return "original_" + original.status, None
    missing = assess(row["incomplete"])
    if missing.status != "unproved":
        return "hints_" + missing.status, None

    spec = MUTATIONS.get(problem.name)
    if execute and spec:
        digest, old, new = spec
        body = row["verified"][len(problem.contract):]
        if not row["sha256"].startswith(digest) or body.count(old) != 1:
            raise ValueError(f"Unexpected source for {problem.name}. Check the dataset revision.")
        bug = problem.contract + body.replace(old, new)
        if assess(bug).status != "unproved":
            raise ValueError(f"Mutation did not produce a proof failure for {problem.name}")
        for variant in ("verified", "incomplete"):
            result = assess(row[variant], True)
            if not result.tests or result.status not in {"verified+tested", "unproved"}:
                raise ValueError(f"{problem.name}/{variant}: {result.status} {result.feedback}")
        failure = assess(bug, True)
        if failure.status != "counterexample":
            raise ValueError(f"{problem.name}: no confirmed wrong output ({failure.status} {failure.feedback})")
        row.update(buggy=bug, witness=failure.feedback)
    return "accepted", row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=Path("build/dafnybench-source.json"))
    parser.add_argument("--download", action="store_true", help="fetch the pinned upstream test.json if missing")
    parser.add_argument("--output", type=Path, default=Path("build/dafnybench.jsonl"))
    parser.add_argument("--limit", type=int, help="maximum pairs to verify after structural filtering")
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--execute", action="store_true", help="run the six curated methods to confirm bugs")
    args = parser.parse_args()
    check_environment(parser)
    if args.download and not args.dataset.exists():
        with urlopen(URL, timeout=60) as response:
            data = response.read()
        if sha256(data).hexdigest() != DIGEST:
            parser.error("Unexpected upstream checksum")
        args.dataset.parent.mkdir(parents=True, exist_ok=True)
        args.dataset.write_bytes(data)
    if args.output.resolve() == args.dataset.resolve():
        parser.error("Keep the source dataset separate from the output")
    if not args.dataset.is_file():
        parser.error("Pass the upstream test.json path with --dataset. See benchmarks/README.md")
    data = args.dataset.read_bytes().replace(b"\r\n", b"\n")
    if sha256(data).hexdigest() != DIGEST:
        parser.error(f"Use test.json at DafnyBench revision {REVISION}")
    records = json.loads(data)
    records.sort(key=lambda r: (Path(r["test_file"]).stem not in MUTATIONS, r["test_file"]))
    if args.jobs < 1 or (args.limit is not None and args.limit < 1):
        parser.error("Use a positive limit and worker count")
    rows = []
    for record in records:
        row = pair(record)
        if row:
            rows.append(row)
            if len(rows) == args.limit:
                break
    print(f"Checking {len(rows)} pairs from {len(records)} source files", flush=True)
    counts = Counter()
    bugs = 0
    with ThreadPoolExecutor(args.jobs) as pool:
        accepted = []
        for index, (status, row) in enumerate(pool.map(lambda r: validate(r, args.execute), rows), 1):
            counts[status] += 1
            if row:
                accepted.append(row)
                if "buggy" in row:
                    bugs += 1
                    print(row["name"], row["witness"], flush=True)
            if index % 10 == 0:
                print(index, dict(counts), flush=True)
    if not accepted:
        parser.error(f"No usable pairs. {dict(counts)}")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text("".join(json.dumps(r) + "\n" for r in accepted), encoding="utf-8")
    print(dict(counts), f"{bugs} confirmed bugs. Saved {args.output}")


if __name__ == "__main__":
    main()
