# Agent pipeline evaluation

This directory holds the evaluation harness for the agent pipeline (plan 06.5):

- `run_suite.py` runs the pipeline over the benchmark suite and scores each run.
- `review_contracts.py` lets a person approve the benchmark contracts.
- `reviewed_contracts.json` holds those approvals. It is written only by
  `review_contracts.py`, after a person has read the contracts. Until then it
  does not exist.

Within the agent pipeline, the harness is the only code that reads
`evaluation/benchmark_manifest.json` and the reference programs. It never opens
the evaluation notes. Those are used only to score a
run after it has ended. Every run starts from public inputs alone:

- the program text (repair) or the requirements and signature (translate)
- the requirements text
- the oracle id

Run ids are ordinals (`001`, `002`, ...), so even the request labels carry
nothing from the manifest or from file names.
`tests/pipeline/test_pipeline_leak_differential.py` checks this. It runs
`evaluate` twice, changing only private inputs, and requires byte-identical
requests to the model.

## 1. Review the contracts (once, by a person)

```bash
export PATH="$PWD/../.tools/dafny-4.11.0/dafny:$PATH"    # freezing needs Dafny
python evaluation/agents/review_contracts.py --reviewer "Your Name"
```

The tool works only in an interactive terminal. For each benchmark it does the
following:

1. It freezes the reference contract from `verified.dfy`, plus any variant whose
   contract freezes differently. Today every variant of a benchmark freezes to
   the same contract.
2. It prints the contract exactly as the pipeline freezes it: helper
   definitions, signature and clauses, followed by the sha256.
3. It asks y/N.

Approved contracts are written as `{sha256, reviewer, timestamp, how}` records.
The tool never overwrites an existing file unless you pass `--force`. If you
approve nothing, it writes nothing.

## 2. Run the suite

```bash
python scripts/run_agents.py evaluate --suite all --repetitions 3 --output build/agent-eval/<name>
python scripts/run_agents.py evaluate --suite all --repetitions 3 --execute --output build/agent-eval/<name>-exec
```

- `--suite` takes `all`, `translate`, `repair`, or comma-separated benchmark
  ids such as `array_max,linear_search`.
- `--execute` lets the pipeline compile and run candidate programs. It enables
  fuzzing inside the loop and, after each run, the holdout check. Without it no
  program is ever executed.
- The usual pipeline options work here too: `--fuzz-cases`, `--fuzz-seed`,
  `--prover-hints`, `--max-output-tokens`, and the budget overrides such as
  `--max-model-calls`. `--holdout-seed` changes the holdout set.
- `--output` must be a new directory. Evaluation directories are never reused.

LLM settings come from the `LLM_*` variables, then from `.env` for any that are
unset. The key is never written to any record.

If `reviewed_contracts.json` is missing, the harness still runs, with no
approvals. Every success then ends as `VERIFIED_UNREVIEWED_CONTRACT`, and the
table says so on its first line.

### What a run of the suite does

| Source | Mode | Scored on |
| --- | --- | --- |
| `requirements.md` + `signature.dfy` | `translate` | verified; contract adequacy against the reference (06.2 evaluator); fuzz and holdout pass |
| `incomplete.dfy` | `repair` | verified; executable fingerprint unchanged; attempts and tokens |
| `buggy.dfy` | `repair` | verified; holdout pass; Corrector diagnosis against the manifest classification |
| `verified.dfy` | `repair` | control: no model call expected |

### Output

`build/agent-eval/<name>/` holds:

- `suite.json`: the settings, the budget, the units, and where the approvals
  came from.
- `runs/<timestamp>-<NNN>/`: one pipeline run directory per run (`run.json`,
  `steps.jsonl`, `calls.jsonl`, `candidates/`, `final.dfy`, `approvals.jsonl`).
- `results.jsonl`: one scored row per run, written as each run finishes.
- `holdout/<benchmark>.json`: the holdout inputs (with `--execute` only).
- `table.md`: the summary table, which is also printed at the end.

## 3. Replay

```bash
python evaluation/agents/run_suite.py --replay build/agent-eval/<name>
```

This checks every run directory listed in `results.jsonl` with
`dafny_agents.pipeline.replay`. It makes no model call and runs no Dafny. For
each run it rebuilds the adopted chain of programs from `steps.jsonl` and
checks every candidate's sha256, `final.dfy`, `run.json` and the call count.

## Reading the table

`verified`, `reviewed` and `adequacy` are separate results, and none follows
from another:

- **verified**: the run succeeded. Dafny verified the final program under its
  frozen contract, and fuzzing found no failure. A `VERIFIED_BUT_WRONG` run is
  not counted here; it shows under statuses.
- **reviewed**: a person approved that exact contract, matched by sha256.
- **adequacy** (translate only): the 06.2 evaluator compared the model's
  contract with the reference contract. The results are:
  - `adequate`
  - `inadequate (unproven)`: Dafny could not prove one of the implications.
    This is not a refutation, so it deserves a human look.
  - `inconclusive`

A program can verify against a contract that is too weak. This is why the
review, the adequacy check and the holdout are all reported.

The other columns:

- **holdout pass**: the final program passed the holdout inputs under the
  strict rule. The fuzz status must be `PASSED` and planned = attempted =
  passed > 0. An empty failure list is not a pass. The holdout inputs are:
  - generated once per benchmark, with no edge cases, a separate seed and 200
    random cases;
  - stripped of every case the in-loop fuzzer also uses, and of repeats.

  They are used only after the run ends, on the final program. They never
  appear in a prompt or in a run record.
- **fingerprint unchanged**: the executable code of the final program equals
  the input's, after erasing comments, loop invariants and assertions. It
  should be unchanged for `incomplete.dfy`. For `buggy.dfy` a change is
  expected.
- **diagnosis (correct/partial/wrong)**: the score of the Corrector's
  diagnosis. The diagnosis scored is the one on the adopted Corrector attempt
  that produced the final program; if no Corrector attempt was adopted, it is
  the first Corrector diagnosis. The mapping is:
  - `implementation_bug` → `implementation_bug`
  - `missing_proof_annotation` → `incomplete_proof`
  - `both` is "partially correct"
  - `contract_suspect` is wrong

  Runs without a diagnosis are listed beside the score:
  - "not diagnosed (Prover solved)": a success with no Corrector call
  - "not diagnosed": a run that failed before any Corrector call
  - "not diagnosed (no model call)"

  None of these counts as wrong.
- **diagnosis coverage**: the runs with a scored diagnosis, out of all runs.
- **model calls**, **Prover calls**, **tokens**, **wall s**: the mean, with the
  range across repetitions when they differ. DeepSeek has no seed control, so
  the range matters. A control (`verified.dfy`) that made a model call is
  flagged.
- "Prover calls spent on buggy inputs" under the table: without `--execute`
  there is no fuzz signal, so a buggy program goes to the Prover first. This
  line is that cost.

## Final statuses

| Status | Meaning |
| --- | --- |
| `VERIFIED_AND_TESTED` | Verified under a reviewed contract, the safeguards passed, and fuzzing passed |
| `VERIFIED_UNTESTED` | The same, but execution was not allowed, or fuzzing was unavailable (the record says why) |
| `VERIFIED_UNREVIEWED_CONTRACT` | Verified, but nobody approved the contract (always the case without `reviewed_contracts.json`) |
| `VERIFIED_BUT_WRONG` | Verified, but fuzzing found oracle failures: the contract is too weak, or the oracle has a bug. This applies whether or not the contract was reviewed. |
| `NEEDS_CONTRACT_REVIEW` | The Corrector reported `contract_suspect` |
| `BUDGET_EXHAUSTED` | Attempts, tokens or time ran out. The best attempt is recorded. |
| `PROVIDER_FAILURE` | The provider failed and the retry also failed, or the request was rejected |
| `INPUT_REJECTED` | The input can't be frozen, failed integrity, or has a vacuous contract |
| `CONTRACT_REJECTED_BY_REVIEWER` | A person declined the frozen contract (CLI `--approve-spec` only) |
| `EVALUATION_ERROR` | The fuzzing harness itself failed. This is not a model failure. |

## Comparisons worth running

Use three repetitions per cell, each with its own `--output`:

- thinking off vs on (`LLM_THINKING`)
- `deepseek-flash` vs `deepseek-v4-pro` (`LLM_MODEL`)
- with vs without `--execute`. Without it the Corrector gets no fuzz
  counterexamples.
- `--prover-hints` on vs off
