# ArrayMax static-analysis evaluation

This evaluation compares Dafny verification, GCC's static analyzer, and an
independent runtime oracle on four ArrayMax cases. The team benchmark and input
generator come from commit `75c10c9`.

## Replay

Use Linux or Ubuntu WSL with Python 3.12 or later, GCC 15.2.0, and Dafny 4.11.0 on
`PATH`. Run from the repository root. Activate the project's virtual environment
first if it provides Python or Dafny.

```sh
source .venv/`bin/`activate
PYTHONPATH="$PWD/src" python3 evaluation/static-analysis/run_comparison.py \
  --output-dir build/static-analysis
```

Use a fresh output directory for each replay. To check reproducibility, run
twice from a clean checkout of the implementation commit and compare the files
with `cmp`.

```sh
PYTHONPATH="$PWD/src" python3 evaluation/static-analysis/run_comparison.py \
  --output-dir build/static-analysis-repeat
cmp build/static-analysis/`results.json` build/static-analysis-repeat/`results.json`
cmp build/static-analysis/`summary.md` build/static-analysis-repeat/`summary.md`
```

| Evidence | Contents |
| --- | --- |
| `results.json` | Stable verification and analysis outcomes, runtime results, oracle comparisons, and parity for every input. |
| `summary.md` | Four-row report table and any unmet expectations. |
| `run.json` | Tool versions, checkout and reference commits, source and object hashes, commands, timeouts, durations, and process exit codes. |
| `raw/` | Stdout and stderr for each recorded command, including GCC JSON and Dafny JSON diagnostics. |
| `fixtures/`, `objects/`, `bin/`, `dafny-builds/` | Generated sources, analyzed C objects, C executables, and Dafny Python builds. |

The replay exits successfully when the observed outcomes match the plan,
including the intentionally rejected proof cases. Absolute paths and timings
in `run.json` and raw tool logs vary between runs. Dafny's execution worker uses
temporary request and response files. The arguments and returned value for each
call are preserved in `results.json`.

## Source mapping and scope

Both implementations initialize the maximum from element zero, scan from index
one while the next index is less than the length, and replace the maximum when
the next element is larger. Dafny specifies a nonempty array and two
postconditions. The result must appear in the array and be at least as large as
every element. The C function assumes a valid buffer of at least the stated
length. The runtime drivers receive arrays of length 1–50 with elements in
`[-100, 100]`, and the scan performs no arithmetic on the elements.

The runner changes one C line for skip-last and one for the one-past-end
control. It checks that the team’s buggy Dafny source changes only the loop guard
and that the incomplete source removes only the invariant stating that every
visited element is at most the current maximum. The latter still runs the
verified scan, so its comparison reuses the verified C results and executes the
incomplete Dafny source independently. The runner generates the Dafny bounds
control by changing the initial read. That control is compile-only in C and
verify-only in Dafny.

GCC sees a concrete caller with a stack array of `[1, 3, 10]`. Its warning
count reflects the analyzer's findings on these C sources and flags. The probe
gives the analyzer the buffer capacity. The pinned corpus supplies the runtime inputs. The
runtime driver links the exact analyzed objects for the two defined C variants.
Dafny verification covers the stated Dafny contract. The three defined Dafny
programs are also built without proof checking so they can be sampled
independently of their verification outcomes.

The ordered runtime corpus contains nine edge cases, twelve generated cases
with seed 42, and the `[1, 3, 10]` witness. Each result is checked against the
independent maximum oracle. The runtime results measure agreement on those 22
inputs. Cross-language parity measures agreement between the two implementations
on the same inputs.
