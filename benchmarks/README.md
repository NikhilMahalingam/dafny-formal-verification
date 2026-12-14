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
