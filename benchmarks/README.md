# Benchmark tasks

| Problem | Input | Accepted output |
| --- | --- | --- |
| max_integer | Two integers | The larger value |
| array_max | A nonempty integer array | Its largest element |
| linear_search | An array and target | Any matching index, or -1 if absent |

For translation, the model receives `requirements.md` and the fixed method
header in `signature.dfy`, including the preconditions and postconditions.
It writes the body and proof annotations. This tests implementation and
proof generation under a supplied specification. It does not measure
whether a model can invent the right contract.

For repair, the model also sees the failing program. Each `buggy.dfy`
contains a one-line implementation error. The two array problems also
have an `incomplete.dfy` with a missing invariant. The reference programs
in `verified.dfy` are for local checks and regression tests.

The runner accepts a single method body and attaches it to the fixed
header. It rejects extra declarations, assumptions and disabled termination
checks. The proof-only step also compares executable tokens. These checks
are designed for the examples here. They do not sandbox generated code.

To inspect just the proof, run `python main.py check linear_search --variant incomplete`.
Add `--execute` to test behavior as well. Testing stops at the first failure,
so a reported test count can be smaller than the number of generated inputs.

## DafnyBench

We use Loughridge et al., [DafnyBench](https://arxiv.org/abs/2406.08467),
and its [pinned test.json](https://github.com/sun-wendy/DafnyBench/blob/0cd28feed9cd0179b07fdb9d002f8c39063658e4/DafnyBench/test.json).
The upstream dataset and prepared JSONL stay in the ignored `build/` directory.

```sh
python prepare_dafnybench.py --download --execute --jobs 4
```

This downloads the dataset once and checks its SHA-256 digest. You can also
pass a local copy of the pinned file with `--dataset PATH`. Preparation
replaces `build/dafnybench.jsonl`. Use `--output PATH` for another subset
and supply that path after `--dafnybench` when running it.

On Windows with Dafny 4.11.0, 143 of 782 records passed the initial filter.
It accepts a standalone method with a postcondition, a matching header,
and the same executable tokens after removing proof annotations. Programs
with multiple declarations or unsupported syntax are outside this prototype.

| Outcome | Pairs |
| --- | ---: |
| Original verified and stripped proof failed | 120 |
| Stripped version still verified | 4 |
| Original proof failed | 1 |
| Original verification tool error or unclassified result | 18 |

The first group supplies the proof tasks. Every proposal must preserve the
original executable fingerprint, even on independent retries. The model
receives the stripped method and contract. Reference answers, filenames,
mutation labels and saved counterexamples stay out of the prompt.

### Injected implementation bugs

These six mutations are local additions to the benchmark. Each changes one
expression in a verified method while retaining its proof annotations.
Preparation with `--execute` checks that the mutation fails verification,
that the original and incomplete variants pass the edge cases, and that
the mutation returns a wrong value on at least one valid input.

| Method | Change | Witness | Expected | Actual |
| --- | --- | --- | ---: | ---: |
| Clover_binary_search | Advance past equal keys | `[-100], -100` | 0 | 1 |
| Clover_cal_sum | Add one instead of the current term | `2` | 3 | 2 |
| Clover_find | Return zero on a miss | `[], -100` | -1 | 0 |
| Clover_integer_square_root | Exclude exact squares | `1` | 1 | 0 |
| Clover_max_array | Skip the last element | `[-100, 100]` | 100 | -100 |
| Clover_min_array | Reverse the update comparison | `[-100, 100]` | -100 | 100 |

The importer checks these six first. Its `--limit` caps candidates before
verification. The evaluator's `--limit` selects accepted problems in order.
Using `--execute` in evaluation restricts the subset to the six supported
oracles. All cases with a given name use the same inputs across strategies.
Report the proof and injected-bug results separately. These counts describe
a filtered subset and cannot be compared directly to full DafnyBench scores.
