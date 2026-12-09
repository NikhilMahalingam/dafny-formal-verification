# Dafny Formal Verification

A small testbed for comparing **formal verification** (Dafny + Z3) with
**oracle-based fuzzing** on the same programs. Each benchmark has a correct
implementation, one with an injected bug, and (for some) one with a deleted
loop invariant. The question is which technique catches which kind of
defect.

This is the groundwork for a later LLM-agent pipeline that translates English
requirements into Dafny and repairs failed proofs. That part isn't built yet.

## Results so far

Seed 42, 100 random inputs plus edge cases per benchmark, Dafny 4.11.0.

| Variant | Dafny | Fuzzing |
| --- | --- | --- |
| `max_integer/verified` | ✅ verified | 107/107 pass |
| `max_integer/buggy` | ❌ proof fails | 3/107 pass |
| `array_max/verified` | ✅ verified | 109/109 pass |
| `array_max/buggy` | ❌ proof fails | 96/109 pass |
| `array_max/incomplete` | ❌ proof fails | 109/109 pass |
| `linear_search/verified` | ✅ verified | 107/107 pass |
| `linear_search/buggy` | ❌ proof fails | 99/107 pass |
| `linear_search/incomplete` | ❌ proof fails | 107/107 pass |

Both techniques caught every injected bug. The interesting rows are the
**incomplete** ones: the code is correct, but a missing invariant makes the
proof fail. Fuzzing can't distinguish these from correct programs, and Dafny
can't distinguish them from buggy ones. Telling them apart is the job of the
planned repair agents.

Details and counterexamples: [evaluation/buggy_benchmarks.md](evaluation/buggy_benchmarks.md).

## Requirements

- Python 3.12+
- [Dafny 4.11.0](https://github.com/dafny-lang/dafny/releases/tag/v4.11.0)
  on `PATH` (the release archive bundles a compatible Z3). Other versions may
  produce diagnostics the parser doesn't recognize.

## Quickstart

```bash
python3.12 -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

python scripts/check_environment.py   # confirms Python and Dafny versions
python -m pytest                      # unit tests; Dafny tests skip if it's missing
```

## Reproduce the results

```bash
# Formal verification only: checks each variant against its expected outcome
python scripts/verify_benchmarks.py

# Fuzzing only
python scripts/fuzz_benchmarks.py --json-output build/fuzzing.json

# Both, side by side (produces the table above)
python scripts/evaluate_benchmarks.py --random-count 100 --seed 42 \
    --json-output build/evaluation.json

# Re-run with the exact inputs from a previous report
python scripts/evaluate_benchmarks.py --replay-inputs build/evaluation.json \
    --json-output build/replay.json
```

Reports record inputs, seeds, tool versions, and SHA-256 hashes of each
source file. A full evaluation run takes about 8 minutes, mostly spent
starting a Python process for each fuzz case.

## Layout

```
benchmarks/<name>/
  requirements.md     English spec
  verified.dfy        correct, fully proved
  buggy.dfy           one-line implementation bug
  incomplete.dfy      one invariant removed (correct code, failing proof)
evaluation/
  benchmark_manifest.json   expected outcomes and ground-truth labels
  buggy_benchmarks.md       write-up of results
src/dafny_agents/
  verification/       run `dafny verify`, parse JSON diagnostics
  fuzzing/            compile to Python, generate inputs, execute, check oracles
  evaluation/         combine both into one report
scripts/              command-line entry points
```

## How it works

1. **Verify.** `dafny verify --json-output` runs on each variant, and its
   diagnostics are classified into statuses like `VERIFIED`,
   `VERIFICATION_FAILED`, and `TIMEOUT`.
2. **Compile.** `dafny build --target:py --no-verify` turns each variant into
   Python, including ones whose proofs fail.
3. **Fuzz.** Seeded random and edge-case inputs run in a fresh subprocess, and
   a Python oracle checks each output.
4. **Compare.** Both outcomes are reported next to the manifest's ground truth.

Compiled benchmarks run as ordinary subprocesses with no sandbox, so only use
trusted inputs.

## Roadmap

- More benchmarks, and integration with [DafnyBench](https://github.com/sun-wendy/DafnyBench)
- LLM agents: requirements → Dafny (Translator), proof annotation (Prover),
  and repair that preserves specifications (Corrector)
- Checks that agents don't weaken specifications or add `assume` statements