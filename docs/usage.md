# Usage

Python API notes. Everything assumes you've run `pip install -e ".[dev]"` and
have Dafny 4.11 on your `PATH`. Run things from the repo root.

## Verify a file

```python
from dafny_agents.verification import verify_file_structured

outcome = verify_file_structured("benchmarks/max_integer/verified.dfy")
print(outcome.status, outcome.verified_count, outcome.error_count)
```

`status` is one of `VERIFIED`, `VERIFICATION_FAILED`, `SYNTAX_ERROR`,
`RESOLUTION_ERROR`, `TIMEOUT`, `TOOL_ERROR`, or `UNKNOWN`. If you just want the
raw Dafny output, use `verify_file`, which returns the exit code and
stdout/stderr. Both take a `timeout` in seconds (default 60).

## Compile and run a benchmark

```python
from dafny_agents.fuzzing import CompilationStatus, compile_file, execute_program

compiled = compile_file("benchmarks/linear_search/verified.dfy", "build/python")
if compiled.status is CompilationStatus.COMPILED:
    result = execute_program(compiled, "LinearSearch", ([2, 4, 6], 6), timeout=5)
    print(result.status, result.returned_value)  #EXECUTED 2
```

Compilation skips verification (`--no-verify`), so buggy and incomplete
variants still build. Compile once, then reuse the result for each input.
Only the three benchmark methods are supported right now.

Note: programs run as plain subprocesses with no sandbox, so don't point this
at code you don't trust.

## Generate inputs

```python
from dafny_agents.fuzzing import generate_inputs

batch = generate_inputs("linear_search", random_count=4, seed=42)
print(batch.edge_cases)
print(batch.random_cases)
```

Defaults: 100 random cases, seed 42, integers in [-100, 100], arrays up to
length 50. Pass the same seed to get the same inputs back.

## Fuzz a benchmark

```python
from dafny_agents.fuzzing import fuzz_program

result = fuzz_program(
    "benchmarks/linear_search/buggy.dfy", "linear_search",
    random_count=20, seed=42,
)
print(result.status, result.passed_tests, result.planned_tests)
for f in result.failures:
    print(f.arguments, "got", f.actual, "expected", f.expected)
```

To compare variants on identical inputs, generate a batch once and pass
`test_inputs=batch.edge_cases + batch.random_cases` to each call.

## Tests

```bash
python -m pytest -m "not dafny_integration and not llm_live"   #fast, no Dafny needed
python -m pytest -m "dafny_integration and not llm_live" -rs      #needs Dafny
```
