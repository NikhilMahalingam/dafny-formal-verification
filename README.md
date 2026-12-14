# Dafny Formal Verification

When Dafny rejects a loop, should a repair agent change the code or supply a
missing invariant? This project uses verification diagnostics and concrete
test failures to help decide.

For example, shorten the loop in [ArrayMax](benchmarks/array_max/verified.dfy)
by one iteration and it returns 3 for `[1, 3, 10]`. Remove the invariant
that bounds the examined prefix instead and the method still returns 10.
Dafny rejects both changes.

## How repair works

The **Translator** turns requirements and a method signature into a Dafny
candidate. You can also start with an existing method. The pipeline freezes
its contract so subsequent repairs have to preserve it.

A failed proof goes to the **Prover**, which can edit proof annotations.
If that fails, the **Corrector** can change the implementation. A failing
test goes straight to the Corrector with the input and observed output.

Verification checks the supplied contract. A person still needs to review
whether that contract captures the intended behavior. The pipeline records
that review separately from verification and testing.

## Quickstart

Use Python 3.12 or later. Install [Dafny 4.11.0](https://github.com/dafny-lang/dafny/releases/tag/v4.11.0)
on your PATH for verification and compilation. The offline unit tests work
without Dafny or an API key.

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
python scripts/check_environment.py
python -m pytest -m "not dafny_integration and not llm_live"
```

In PowerShell, use `.\.venv\Scripts\Activate.ps1` for activation.

## Reproduce the ArrayMax comparison

```sh
python scripts/evaluate_benchmarks.py --benchmark array_max --random-count 100 --seed 42
```

This command compiles and runs local benchmark code without a sandbox.
Use trusted sources. Omit `--benchmark array_max` to run all three problems.

## Baseline results

The [recorded run](evaluation/buggy_benchmarks.md#combined-verification-and-fuzzing-evaluation)
used seed 42 and 100 random inputs plus edge cases per problem. These results
measure the original benchmark variants before any agent repairs.

| Variant | Dafny | Fuzzing |
| --- | --- | --- |
| `max_integer/verified` | verified | 107/107 pass |
| `max_integer/buggy` | proof fails | 3/107 pass |
| `array_max/verified` | verified | 109/109 pass |
| `array_max/buggy` | proof fails | 96/109 pass |
| `array_max/incomplete` | proof fails | 109/109 pass |
| `linear_search/verified` | verified | 107/107 pass |
| `linear_search/buggy` | proof fails | 99/107 pass |
| `linear_search/incomplete` | proof fails | 107/107 pass |

Only eight inputs exposed the linear search bug. The loop skips the last
element, so a search fails when the target appears only there. Both variants
with missing invariants passed every sampled test. A passing sample can still
miss a bug.

## Try an agent repair

[Configure a model endpoint](docs/agents.md#llm-endpoint) first. This command
sends the example to the configured provider and can incur API charges.

```sh
python scripts/run_agents.py repair benchmarks/array_max/buggy.dfy --approve-spec
```

Review the proposed contract in the terminal. Execution of generated programs
is opt-in. Only use `--execute` in an environment where you trust the code
to run with your account's permissions.

## Further reading

- [Python examples and tests](docs/usage.md)
- [Verification, fuzzing and replay](docs/benchmarks.md)
- [Agent configuration, safeguards and run statuses](docs/agents.md)
- [Benchmark inputs and oracles](benchmarks/README.md)
- [Evaluating the agents](evaluation/agents/README.md)
