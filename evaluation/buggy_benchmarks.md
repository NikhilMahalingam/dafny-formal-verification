# Buggy benchmark evaluation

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
