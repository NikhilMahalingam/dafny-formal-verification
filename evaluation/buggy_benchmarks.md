# Benchmark evaluation

## What does a failed proof tell us?

Consider two changes to array maximum. Stopping the loop one element early
returns 3 for `[1, 3, 10]`. Removing the invariant that bounds the examined
prefix leaves the executable code unchanged. Dafny rejects both versions.

In the [combined run](#combined-verification-and-fuzzing-evaluation), the
early exit produced 13 wrong answers in 109 cases. The version missing an
invariant passed all 109. A counterexample gives a repair agent a concrete
input to investigate. Passing every sampled case still leaves open the
possibility of a bug on another input.

## Experiment design

This document contains ground truth for evaluating repairs. Provide the Dafny
source to the agents separately from these notes.

Each buggy variant changes one implementation line. Method signatures,
preconditions, postconditions, frame conditions, and loop proof annotations
match the verified originals.

## Dafny verification

With Dafny 4.11.0 on Windows, `dafny resolve` exited with status 0 for each
buggy file. Running `dafny verify` on each file individually produced the
following results. Each buggy file exited with status 4.

| Benchmark | Buggy result | Verified original |
| --- | --- | --- |
| [Maximum of two integers](../benchmarks/max_integer/buggy.dfy) | 0 verified, 2 errors | 1 verified, 0 errors |
| [Array maximum](../benchmarks/array_max/buggy.dfy) | 1 verified, 1 error | 2 verified, 0 errors |
| [Linear search](../benchmarks/linear_search/buggy.dfy) | 1 verified, 1 error | 2 verified, 0 errors |

- **Maximum of two integers.** Reversing the comparison selects the smaller
  input. Dafny reports that the result can violate each of the two lower
  bounds, depending on which input is larger.
- **Array maximum.** The loop stops before examining the final element of an
  array with at least two elements. The running maximum still bounds the
  examined prefix, but the postcondition requires it to bound the entire
  array.
- **Linear search.** The loop skips the final element of a nonempty array.
  When the method returns `-1`, the prefix invariant leaves the final element
  unchecked, so Dafny cannot prove that the target is absent.

## Concrete counterexamples

All inputs satisfy the original preconditions. The expected outputs were also
observed when running the verified implementations on the same inputs.

| Benchmark | Input | Expected | Observed from buggy code |
| --- | --- | ---: | ---: |
| Maximum of two integers | `5, 3` | 5 | 3 |
| Array maximum | `[1, 3, 10]` | 10 | 3 |
| Linear search | `[2, 4, 6]`, target `6` | 2 | -1 |

To reproduce the concrete runs, save this small harness as
`build/buggy_examples.dfy` in the repository. Git ignores `build/`.

```dafny
include "../benchmarks/max_integer/buggy.dfy"
include "../benchmarks/array_max/buggy.dfy"
include "../benchmarks/linear_search/buggy.dfy"

method Main() {
  var pairResult := MaxInteger(5, 3);
  var arrayValues := new int[] [1, 3, 10];
  var arrayResult := ArrayMax(arrayValues);
  var searchValues := new int[] [2, 4, 6];
  var searchResult := LinearSearch(searchValues, 6);

  print "MaxInteger: ", pairResult, "\n";
  print "ArrayMax: ", arrayResult, "\n";
  print "LinearSearch: ", searchResult, "\n";
}
```

With Dafny and Python on `PATH`, run from the repository root:

```sh
dafny run --target py --no-verify build/buggy_examples.dfy
```

The `--no-verify` option is used for this execution step so the failed proofs
do not prevent compilation. To run the originals, copy the harness to
`build/verified_examples.dfy`, change each include to `verified.dfy`, and run
`dafny run --target py build/verified_examples.dfy` with verification enabled.

## Incomplete proof variants

Each incomplete variant deletes exactly one invariant from its verified
counterpart. The method signature, contract, termination measure, and
executable code are identical. The unchanged executable code and verified
contract establish the expected behavior. The sample runs below check that
behavior on representative inputs.

### Removed invariants and verification results

- **Array maximum.** Removed
  `invariant forall index :: 0 <= index < nextIndex ==> values[index] <= maximum`.
  The remaining invariants establish that the candidate occurs in the
  examined prefix. The removed invariant is needed to show that it bounds
  every element of that prefix. At loop exit the prefix is the whole array,
  so without that bound Dafny cannot prove the universal postcondition.
- **Linear search.** Removed
  `invariant forall position :: 0 <= position < nextIndex ==> values[position] != target`.
  This invariant carries forward the fact that every examined element is
  different from the target. When the scan reaches the end, the fact applies
  to the whole array and justifies the absence postcondition on the `-1` return.

With Dafny 4.11.0 on Windows, `dafny resolve` succeeded for both incomplete
files. Each individual `dafny verify` run exited with status 4 and reported
`Dafny program verifier finished with 1 verified, 1 error`. In temporary
copies, restoring just the removed invariant reproduced the verified source.
Both restored copies reported `Dafny program verifier finished with 2 verified, 0 errors`.

### Behavior on the Python target

All 11 outputs matched the verified implementations and the expected
results. For the duplicate search target, index 0 is the observed match.
The contract allows any matching index.

| Benchmark | Input | Target | Verified output | Incomplete output |
| --- | --- | ---: | ---: | ---: |
| Array maximum | `[7]` | | 7 | 7 |
| Array maximum | `[-9, -2, -5]` | | -2 | -2 |
| Array maximum | `[4, 4, 1, 4]` | | 4 | 4 |
| Array maximum | `[1, 3, 10]` | | 10 | 10 |
| Linear search | `[]` | 6 | -1 | -1 |
| Linear search | `[7]` | 7 | 0 | 0 |
| Linear search | `[7]` | 0 | -1 | -1 |
| Linear search | `[-9, -2, -5]` | -2 | 1 | 1 |
| Linear search | `[4, 4, 1, 4]` | 4 | 0 | 0 |
| Linear search | `[2, 4, 6]` | 6 | 2 | 2 |
| Linear search | `[2, 4, 6]` | 5 | -1 | -1 |

Save the extended harness as `build/incomplete_examples.dfy`:

```dafny
include "../benchmarks/array_max/incomplete.dfy"
include "../benchmarks/linear_search/incomplete.dfy"

method ShowMax(caseName: string, values: array<int>)
  requires values.Length > 0
{
  var result := ArrayMax(values);
  print "ArrayMax ", caseName, ": ", result, "\n";
}

method ShowSearch(caseName: string, values: array<int>, target: int)
{
  var result := LinearSearch(values, target);
  print "LinearSearch ", caseName, ": ", result, "\n";
}

method Main()
{
  var singleton := new int[] [7];
  var negatives := new int[] [-9, -2, -5];
  var duplicates := new int[] [4, 4, 1, 4];
  var maximumAtEnd := new int[] [1, 3, 10];
  var searchValues := new int[] [2, 4, 6];
  var empty := new int[0];

  ShowMax("singleton", singleton);
  ShowMax("negatives", negatives);
  ShowMax("duplicates", duplicates);
  ShowMax("final maximum", maximumAtEnd);

  ShowSearch("empty", empty, 6);
  ShowSearch("singleton hit", singleton, 7);
  ShowSearch("singleton miss", singleton, 0);
  ShowSearch("negative target", negatives, -2);
  ShowSearch("duplicate target", duplicates, 4);
  ShowSearch("final match", searchValues, 6);
  ShowSearch("absent target", searchValues, 5);
}
```

Copy it to `build/verified_proof_examples.dfy` and change both includes to
`verified.dfy`. From the repository root with Dafny and Python on `PATH`, run:

```sh
dafny run --target py --no-verify build/incomplete_examples.dfy
dafny run --target py build/verified_proof_examples.dfy
```

Use `--no-verify` only to execute the incomplete variants. The separate
`dafny verify` runs above check the proofs with verification enabled.

## Python verification interface smoke test

Calling `verify_file` with Dafny 4.11.0 on Windows produced these results:

| Source | Exit code | Dafny summary | Elapsed time |
| --- | ---: | --- | ---: |
| `benchmarks/max_integer/verified.dfy` | 0 | 1 verified, 0 errors | 2.252 s |
| `benchmarks/max_integer/buggy.dfy` | 4 | 0 verified, 2 errors | 1.571 s |
| `benchmarks/array_max/incomplete.dfy` | 4 | 1 verified, 1 error | 1.877 s |

All three runs completed before the default timeout. Dafny wrote the
verification summaries and postcondition diagnostics to stdout, with empty
stderr on these runs.

## Automated verification run

The manifest runner completed on Windows with Dafny 4.11.0:

| Benchmark / variant | Expected | Observed | Elapsed |
| --- | --- | --- | ---: |
| `max_integer/verified` | pass | VERIFIED | 3.146 s |
| `max_integer/buggy` | fail | VERIFICATION_FAILED | 3.230 s |
| `array_max/verified` | pass | VERIFIED | 3.412 s |
| `array_max/buggy` | fail | VERIFICATION_FAILED | 3.382 s |
| `array_max/incomplete` | fail | VERIFICATION_FAILED | 3.399 s |
| `linear_search/verified` | pass | VERIFIED | 3.384 s |
| `linear_search/buggy` | fail | VERIFICATION_FAILED | 3.319 s |
| `linear_search/incomplete` | fail | VERIFICATION_FAILED | 3.496 s |

All 8 outcomes matched: 3 verified and 5 proof failures, with no timeouts,
tool, syntax, or resolution errors, or unknown outcomes. The total
verification runtime was 26.768 seconds. To reproduce the check with a new
JSON report, run from the repository root:

```sh
python scripts/verify_benchmarks.py --json-output build/verification-results.json
```

## Dafny-to-Python compilation run

On Windows with Dafny 4.11.0, `compile_file` reported `COMPILED` for each
variant. Dafny reported that it skipped verification on all eight builds.

| Source | Exit code | Generated files | Elapsed |
| --- | ---: | ---: | ---: |
| `max_integer/verified.dfy` | 0 | 5 | 1.442 s |
| `max_integer/buggy.dfy` | 0 | 5 | 1.180 s |
| `array_max/verified.dfy` | 0 | 5 | 1.316 s |
| `array_max/buggy.dfy` | 0 | 5 | 1.360 s |
| `array_max/incomplete.dfy` | 0 | 5 | 1.389 s |
| `linear_search/verified.dfy` | 0 | 5 | 1.241 s |
| `linear_search/buggy.dfy` | 0 | 5 | 1.195 s |
| `linear_search/incomplete.dfy` | 0 | 5 | 1.262 s |

Each output contained `module_.py`, `__main__.py`, `_dafny/__init__.py`,
`System_/__init__.py`, and `program-py.dtr`. Dafny printed `Can't list`
messages during the bytecode step for the output paths containing spaces.
Python parsed every generated `.py` file. No generated module was imported
or executed.

Separate input probes returned `COMPILATION_FAILED` for invalid syntax and
a type error (exit 2), and for a method declaration without a body (exit 3).
The separate verification regression still matched all eight expectations.

## Compiled Python execution run

All eight variants compiled and executed with Dafny 4.11.0 and Python 3.12 on
Windows. Each variant was compiled once. The inputs for each group were:

- Integer maximum: `(5, 3)`, `(-5, -2)`, and `(4, 4)`.
- Array maximum: `[1, 3, 10]`, `[-5, -2, -8]`, `[7]`, and `[3, 3, 3]`.
- Linear search: `[2, 4, 6]` for `6` and for `5`, `[1, 2, 2, 3]` for `2`,
  and `[]` for `1`.

| Variant | Observed values in input order | Oracle failures |
| --- | --- | --- |
| `max_integer/verified` | `[5, -2, 4]` | None |
| `max_integer/buggy` | `[3, -5, 4]` | First and second inputs |
| `array_max/verified` | `[10, -2, 7, 3]` | None |
| `array_max/buggy` | `[3, -2, 7, 3]` | First input |
| `array_max/incomplete` | `[10, -2, 7, 3]` | None |
| `linear_search/verified` | `[2, -1, 1, -1]` | None |
| `linear_search/buggy` | `[-1, -1, 1, -1]` | First input |
| `linear_search/incomplete` | `[2, -1, 1, -1]` | None |

All 30 calls returned `EXECUTED`. The separate oracle checks accepted 26
results. Live fixtures also checked timeout cleanup for an infinite loop,
runtime and adapter error handling, and repeated calls with a mutated Dafny
array and JSON-like program output.

## Automated oracle fuzzing

On Windows with Dafny 4.11.0 and Python 3.12.1, each variant of a benchmark
used the same batch of 12 random cases from seed 42 plus the generator's
default edge cases. All planned cases ran. Every compilation succeeded, and
there were zero runtime errors, timeouts, or unevaluated cases.

| Variant | Passed | Incorrect edge cases | Incorrect random cases |
| --- | ---: | ---: | ---: |
| `max_integer/verified` | 19/19 | 0 | 0 |
| `max_integer/buggy` | 3/19 | 4 | 12 |
| `array_max/verified` | 21/21 | 0 | 0 |
| `array_max/buggy` | 16/21 | 4 | 1 |
| `array_max/incomplete` | 21/21 | 0 | 0 |
| `linear_search/verified` | 19/19 | 0 | 0 |
| `linear_search/buggy` | 16/19 | 3 | 0 |
| `linear_search/incomplete` | 19/19 | 0 | 0 |

These inputs show a failure in each buggy variant.

| Variant | Input | Observed | Expected |
| --- | --- | ---: | ---: |
| `max_integer/buggy` | `(63, -72)` | -72 | 63 |
| `array_max/buggy` | `[-100, 0, 100]` | 0 | 100 |
| `linear_search/buggy` | `[-100, 100]`, target `100` | -1 | 1 |

Separate predefined-input runs reproduced all three counterexamples listed
above under Concrete counterexamples. Linear search's failures in the
generated batch came from edge cases. The oracle accepts any valid matching
index, including when the array contains duplicates.

The integration test prints every failing input when run with `-s`.

```sh
python -m pytest tests/integration/test_fuzzing_integration.py -q -s
```

## Combined verification and fuzzing evaluation

The combined runner evaluated all eight variants on Windows with Dafny 4.11.0
and Python 3.12.1. Each benchmark used seed 42, 100 random cases, and the default
edge cases. All three timeouts were 60 seconds. Each variant of a benchmark
used the same input batch.

| Variant | Verification | Fuzzing passed | Incorrect edge cases | Incorrect random cases |
| --- | --- | ---: | ---: | ---: |
| `max_integer/verified` | Verified | 107/107 | 0 | 0 |
| `max_integer/buggy` | Proof failed | 3/107 | 4 | 100 |
| `array_max/verified` | Verified | 109/109 | 0 | 0 |
| `array_max/buggy` | Proof failed | 96/109 | 4 | 9 |
| `array_max/incomplete` | Proof failed | 109/109 | 0 | 0 |
| `linear_search/verified` | Verified | 107/107 | 0 | 0 |
| `linear_search/buggy` | Proof failed | 99/107 | 3 | 5 |
| `linear_search/incomplete` | Proof failed | 107/107 | 0 | 0 |

All 862 test cases ran. Fuzzing exposed all three eligible injected bugs, and
all three failed formal verification. Both incomplete-proof variants failed
verification and passed all fuzz tests. There were zero runtime, compilation,
tool, or evaluation errors, timeouts, or variants flagged for manual review.
The full run took 482.750 seconds, including 453.332 seconds across the fuzzing
runs and 28.571 seconds across the verification runs.

The random batch produced these counterexamples.

| Variant | Input | Observed | Expected |
| --- | --- | ---: | ---: |
| `max_integer/buggy` | `(51, 8)` | 8 | 51 |
| `array_max/buggy` | `[-71, -34]` | -71 | -34 |
| `linear_search/buggy` | `[69, -14, 34]`, target `34` | -1 | 2 |

Run the same configuration and save the exact inputs and diagnostics locally.

```sh
python scripts/evaluate_benchmarks.py --random-count 100 --seed 42 --json-output build/evaluation.json
```
