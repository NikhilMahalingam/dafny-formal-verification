# Dafny Formal Verification

This project lays the groundwork for a multi-agent formal verification framework.
Dafny and Z3 will verify programs against their specifications. Python will
orchestrate the agents and fuzz compiled programs.

The planned Translator will turn English requirements into Dafny code and
specifications. The Prover will add invariants, assertions, and lemmas. The
Corrector will repair code or proof annotations while preserving the original
specifications. The framework will support a full pipeline from English
requirements and a repair mode for existing Dafny code.

The repository contains the package scaffold, development tools, and verified
Dafny benchmarks.

## Set up Python

From the repository root, create a virtual environment with Python 3.12 or later.
The commands below use Python 3.12, which is also used in CI.

### Windows (PowerShell)

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe scripts/check_environment.py
.\.venv\Scripts\python.exe -m pytest
```

### Linux (Bash)

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -e ".[dev]"
.venv/bin/python scripts/check_environment.py
.venv/bin/python -m pytest
```

On Linux, install your distribution's Python virtual environment package if
`venv` is unavailable. CI installs the package and runs pytest on Windows and
Linux. The unit tests require no Dafny installation or API key. Dafny
integration tests skip when the CLI is unavailable.

## Check Dafny

For a consistent local version, download the platform archive from the
[Dafny 4.11.0 release](https://github.com/dafny-lang/dafny/releases/tag/v4.11.0).
Follow the [binary installation guide](https://dafny.org/latest/Installation)
and add the extracted `dafny` directory to `PATH`. The archive includes a
compatible Z3. Run `dafny --version` in a new terminal to check that it is
available, then rerun the environment check above.

The script prints the version of the Python interpreter running it and checks
`dafny --version`. If Dafny is absent, the script reports it and exits
successfully. If Dafny is present but the version check fails, the script
reports the error and exits with status 1.

## Verify the benchmarks

With Dafny on `PATH`, run these commands from the repository root:

```sh
dafny verify benchmarks/max_integer/verified.dfy
dafny verify benchmarks/array_max/verified.dfy
dafny verify benchmarks/linear_search/verified.dfy
```

Dafny checks the specifications for the maximum of two integers, the maximum
of a nonempty array, and linear search. For the two array benchmarks, it also
checks that array accesses stay within bounds and that the loops terminate.

### Verify an individual file

Run `dafny verify path/to/program.dfy` with Dafny on `PATH`. For a path
containing spaces, quote it in the terminal.

With the Python package installed, the same verification is available from
Python:

```python
from dafny_agents.verification import verify_file

result = verify_file("benchmarks/max_integer/verified.dfy", timeout=60)
print(result.exit_code, result.elapsed_seconds)
print(result.stdout, end="")
```

`verify_file` accepts a string or path object and can verify files outside the
benchmark suite. It returns Dafny's exit code and unparsed `stdout` and
`stderr`. Set `timeout` to a finite, positive number of seconds (default 60).
A subprocess timeout sets `timed_out` and retains available partial output.
An unreadable source, invalid timeout, or launch failure sets `error`. In
these cases, `exit_code` is `None`.

Use `verify_file_structured` when you need a status and diagnostics:

```python
from dafny_agents.verification import verify_file_structured

outcome = verify_file_structured("benchmarks/max_integer/verified.dfy")
print(outcome.status, outcome.verified_count, outcome.error_count)
```

This interface uses Dafny 4.11's `--json-output`. The outcome includes
`raw` for the original process result, including both output streams.
Diagnostics retain Dafny's one-based lines and zero-based columns.

| Status | Meaning |
| --- | --- |
| `VERIFIED` | Dafny accepted the program against its supplied formal specification. |
| `VERIFICATION_FAILED` | Dafny reported an unproved obligation. |
| `SYNTAX_ERROR` | Dafny could not parse the source. |
| `RESOLUTION_ERROR` | Dafny could not resolve a name or type-check the source. |
| `TIMEOUT` | The process or Dafny's internal verification time limit expired. |
| `TOOL_ERROR` | The verifier could not run or reported a tool failure. |
| `UNKNOWN` | The result was unfamiliar or ambiguous. |

For `TIMEOUT`, `timeout_origin` is `subprocess` when Python stopped the run
and `dafny` when Dafny reported an internal limit. A proof failure describes
what Dafny could not prove. Successful Dafny verification establishes
correctness against the supplied formal specification. Specification
preservation and safeguards against unproven assumptions are planned for
Task 05.

On Linux, timeout cleanup signals the Dafny process group. On Windows, the
runner attaches Dafny to a Job Object at launch and falls back to `taskkill`
when necessary. A process that leaves the group or starts before Windows job
assignment can escape cleanup. If Windows denies both job and tree
termination, the runner attempts to stop Dafny itself and reports the cleanup error.
Process launch and bounded cleanup can add time beyond the configured wait.

### Check the benchmark suite

With Dafny on `PATH` and the Python package installed, run from the repository
root:

```sh
python scripts/verify_benchmarks.py
python scripts/verify_benchmarks.py --benchmark array_max --timeout 30
python scripts/verify_benchmarks.py --json-output build/verification-results.json
```

The runner reads the evaluation manifest. The timeout is per variant and
defaults to 60 seconds. JSON reports contain diagnostics and raw Dafny output.
Use a new output path for each report.

The command exits with 0 if every result matches its expectation, or 1 if
there is a mismatch. An expected failure matches only a proof failure.
Syntax errors, resolution errors, tool errors, timeouts, and unknown results
always count as mismatches.

### Run the verification tests

With the development dependencies installed, run the unit tests separately
from the live Dafny tests:

```sh
python -m pytest -m "not dafny_integration"
python -m pytest -m dafny_integration -rs
```

The integration tests use temporary files outside the benchmark suite and skip
when Dafny is not on `PATH`. The structured diagnostics are validated against
Dafny 4.11.0.

## Compile to Python

With Dafny and Python on `PATH`, call the compiler from the installed package:

```python
from dafny_agents.fuzzing import compile_file

result = compile_file("benchmarks/array_max/buggy.dfy", "build/python", timeout=60)
print(result.status, result.output_directory)
```

The compiler calls `dafny build --target:py --no-verify`. Disabling
verification lets future fuzzing exercise implementations with failed or
incomplete proofs. A successful build reports that Dafny emitted Python
files. It provides no proof of correctness and does not run the program.

Each call uses a fresh build directory under the requested output root. On
success, `output_directory` points to the generated `program-py` directory,
and `generated_files` lists its files, including the Dafny runtime. Keep the
directory together if moving the artifacts. The result also includes the exit
code, elapsed time, raw output, and timeout flag. Parse, type, and backend
errors produce `COMPILATION_FAILED`. The timeout defaults to 60 seconds.

The Python target supports a subset of Dafny's features and represents arrays
and sequences with runtime types. See the
[Dafny Python target guide](https://dafny.org/v4.11.0/DafnyRef/integration-py/IntegrationPython).
On Windows, Dafny 4.11.0 can print `Can't list` messages during its bytecode
step if the output path contains spaces. The interface keeps those messages
and returns the generated sources when the build exits successfully.

## Execute a compiled benchmark

Compile once and reuse the result for each input.

```python
from dafny_agents.fuzzing import CompilationStatus, compile_file, execute_program

compiled = compile_file("benchmarks/linear_search/verified.dfy", "build/python")
if compiled.status is CompilationStatus.COMPILED:
    result = execute_program(compiled, "LinearSearch", ([2, 4, 6], 6), timeout=5)
    print(result.status, result.returned_value)
```

`execute_program` accepts a successful compilation result or its generated
Python directory. The Dafny 4.11 adapter supports the three benchmark
methods. Integers pass through as Python `int` values, and each list of
integers is copied into a new Dafny runtime array inside the worker. The
adapter expects one integer return value.

Each call starts a fresh Python subprocess. Request and response JSON files
are separate from stdout and stderr. The result includes the exit code,
elapsed time, captured streams, timeout flag, and error details. Statuses
distinguish execution, adapter errors, runtime exceptions, tool errors, and
timeouts. The default timeout is 60 seconds.

Use this interface only with **trusted local benchmark artifacts**. A
subprocess is not a security sandbox. `EXECUTED` means the method returned a
value. Correctness and formal verification are separate checks.

## Generate benchmark inputs

```python
from dataclasses import asdict
from dafny_agents.fuzzing import generate_inputs

batch = generate_inputs("linear_search", random_count=4, seed=42, max_array_length=5)
print(batch.edge_cases)
print(batch.random_cases)
replayed = generate_inputs(**asdict(batch.config))
```

Each case is an argument tuple that can be passed to `execute_program`.
Generate a batch once and reuse it for every variant of the benchmark. The
generator uses the benchmark ID and settings without consulting variant
metadata. It only generates inputs.

The defaults are 100 random cases, seed 42, an inclusive integer range of
`(-100, 100)`, and a maximum array length of 50. Use `random_count=0` for
edge cases only or `include_edge_cases=False` for random cases only. Edges
respect the bounds, so widen the range to test large integers. Array maximum
requires a positive length limit. For linear search, random cases alternate
hits and misses when the limit is positive. With a one-value range, misses
use empty arrays. A zero length limit permits only empty searches.

## Fuzz a benchmark implementation

Run this Python example from the repository root with Dafny and Python on
`PATH`.

```python
from dafny_agents.fuzzing import fuzz_program

result = fuzz_program(
    "benchmarks/linear_search/verified.dfy", "linear_search",
    random_count=12, seed=42, compilation_timeout=30, execution_timeout=5,
    include_edge_cases=True, stop_on_first_failure=False,
)
print(result.status, result.passed_tests, result.planned_tests)
for failure in result.failures:
    print(failure.category, failure.arguments, failure.actual, failure.expected)
```

The runner builds the Python target once with Dafny verification disabled,
then executes valid cases and checks their outputs against the benchmark oracle.
`test_inputs` accepts an iterable of argument tuples or lists and replaces
generation. For example, pass `batch.edge_cases + batch.random_cases` from
`generate_inputs` to run the same inputs on multiple implementations. The
result records the generation settings when the runner generates the cases.

Each failure retains its input and any available subprocess diagnostics. A
run passes only when it evaluates at least one case and every planned case
passes. The summary counts invalid, skipped, and otherwise unevaluated
cases separately from incorrect outputs, runtime errors, and timeouts.
When several categories occur, the overall status reports incorrect output
first, then runtime error, then timeout, and the counts retain all outcomes.
Early stopping applies to those three behavioral failures and `unexecuted_tests`
counts planned cases that never reached the executor, including invalid inputs.

Build and execution artifacts are temporary. Compilation paths in the result
are diagnostic references after cleanup. Fuzzing only checks the sampled inputs.
Use trusted local benchmarks because subprocesses run with your account's
permissions. With Dafny installed, you can run the live fuzzing tests directly.

```sh
python -m pytest tests/integration/test_fuzzing_integration.py
```

## Fuzz and evaluate the benchmark suite

Run oracle fuzzing by itself or compare it with formal verification. Both
commands read the local benchmark manifest. Run them from the repository root
with the Python package installed and Dafny on `PATH`.

```sh
python scripts/fuzz_benchmarks.py --benchmark array_max --json-output build/fuzzing.json
python scripts/evaluate_benchmarks.py --random-count 100 --seed 42 --json-output build/evaluation.json
python scripts/evaluate_benchmarks.py --replay-inputs build/evaluation.json --json-output build/replay.json
```

Omit `--benchmark` to run the entire suite. The defaults are 100 random cases
per benchmark, seed 42, and edge cases enabled. Use `--no-edge-cases` for a
random-only run. `--compilation-timeout`, `--execution-timeout`, and the
combined command's `--verification-timeout` default to 60 seconds. Execution
uses that limit per test case. The commands write a new report when given
`--json-output`. The `build/` directory is ignored by Git.

Each variant uses the same batch as the other variants of its benchmark. The
JSON report records exact input batches, generation settings, tool versions,
source SHA-256 hashes, statuses, timings, and diagnostics. `--replay-inputs`
loads inputs and settings from either command's report. You can select a subset
or override timeouts when replaying. Compare the recorded source hashes if
the repository has changed.

The combined command runs both approaches independently and adds the manifest's
expectations and ground truth to the report. A benchmark without local fuzzing
support has a fuzzing status of `NOT_EVALUATED` and can still be verified.
A verified variant with a fuzzing failure is flagged for manual review. Bug
detection rates use all selected injected bugs as the denominator and list
unevaluated variants separately. A run can expose a bug and still be marked
incomplete if some test cases could not be evaluated. Compilation errors,
execution errors, and timeouts have separate counts. Fuzzing counts
oracle-confirmed incorrect outputs as detections. The commands return exit
code 1 for run errors such as timeouts or missing tools. Proof failures and
incorrect outputs are measured outcomes. See the
[benchmark evaluation notes](evaluation/buggy_benchmarks.md) for results and
counterexamples.

## Preserve a reviewed Dafny specification

The Python interface takes Dafny source text. Freeze the reviewed original once
and keep that object for every attempt to change the implementation or proof.

```python
from pathlib import Path

from dafny_agents.safeguards import check_specification, freeze_specification

reviewed = Path("benchmarks/array_max/verified.dfy").read_text(encoding="utf-8")
frozen = freeze_specification(reviewed)
candidate = Path("benchmarks/array_max/incomplete.dfy").read_text(encoding="utf-8")
result = check_specification(frozen, candidate)
print(result.preserved, result.changes, result.error)
```

`FrozenSpecification` contains the method name, source signature, ordered
contract clauses, helper definitions, and a SHA-256 digest. The check returns
a `SpecificationCheck` with `preserved`, `changes` such as `("ensures",)` or
`("dependency:Allowed",)`, and `error` when comparison was unavailable.
`freeze_specification` raises `SpecificationError` when the original cannot be
processed. Missing Dafny, resolution errors, and unsupported source layouts
reject the candidate with an explanation.

A lexical scan tracks comments, literals, and delimiters. The safeguard then
uses `dafny resolve --print` to confirm the declaration boundaries. This was
tested with Dafny 4.11.0. It compares the original protected text directly, so
even a formatting change inside the protected text can trigger a rejection.
Multiline clauses and quantified expressions are supported. The editable method
body can contain changes to executable statements, assertions, loop invariants,
and loop termination measures. Loop-level `decreases *` is rejected.

The supported layout is a single top-level method with a body and optional
top-level function or predicate definitions with bodies. All such helpers are
protected, including transitive dependencies. Modules, classes, imports,
includes, extra methods, and clauses with ungrouped brace expressions are outside
this subset. The safeguard checks specification preservation. Verification
directives and assumptions are checked separately by the integrity safeguard
(see "Check an agent's candidate program").

## Benchmark plans

The custom benchmarks will support development, logic repair, fuzzing, and
end-to-end evaluation. See the [benchmark guide](benchmarks/README.md) for
the oracles, manifest, and planned separation of agent inputs from ground truth.

DafnyBench will help scale experiments in proof annotation generation and
proof repair. Its integration will be handled in a separate future task.

## LLM endpoint

The agents call any OpenAI-compatible Chat Completions endpoint through
`dafny_agents.llm`. Copy `.env.example` to `.env`, which Git ignores, and set
`LLM_API_KEY`. The key is read from the environment or `.env` only and is
never written to logs or run records. Check the connection with:

```bash
python scripts/check_llm.py
```

It exits with status 1 and a message if the key is missing or the call fails.

DeepSeek is the default, so only `LLM_API_KEY` is needed. To switch
endpoints, change the environment only:

```bash
# OpenAI
LLM_BASE_URL=https://api.openai.com/v1
LLM_MODEL=gpt-4.1-mini
LLM_THINKING=provider_default

# Local Ollama (any non-empty key works)
LLM_BASE_URL=http://localhost:11434/v1
LLM_MODEL=qwen2.5-coder
LLM_API_KEY=ollama
LLM_THINKING=provider_default
```

vLLM works the same way with `LLM_BASE_URL=http://localhost:8000/v1` and the
served model name. Set `LLM_THINKING=provider_default` for any server other
than DeepSeek; otherwise a top-level `thinking` field is sent, which strict
servers reject. SDK retries are off (`LLM_MAX_RETRIES=0`), so every request is
visible to the caller's budget. Unit tests use `dafny_agents.llm.testing.FakeProvider`
and need no key or network.

## Check an agent's candidate program

Agents (below) return complete Dafny programs. `evaluate_candidate` decides
whether a proposal counts, running these checks in order and stopping at the
first rejection:

1. `check_integrity` (pure Python) rejects `assume`, `expect`, `print`, any
   `{:...}` or `@` attribute, `decreases *`, `include`, `import`, `module`,
   `class`, `trait`, `iterator`, `extern`, declarations and loops without a
   body, and non-ASCII identifiers. Comments and string literals never
   trigger it.
2. When the executable code must not change (the Prover), the executable
   fingerprint must equal the original's. It ignores comments, loop
   `invariant` and `decreases` clauses and plain `assert e;` statements, and
   nothing else.
3. With a frozen contract, `check_specification` must report it preserved.
4. Dafny verifies the program as `candidate.dfy` in a temporary directory.
   Success also needs Dafny's per-method log to show that the target method
   itself verified, so a file whose method has no proof obligations is
   `no_obligations`, not `verified`.

```python
from dafny_agents.agents import check_contract_vacuity, evaluate_candidate
from dafny_agents.safeguards import freeze_specification

frozen = freeze_specification(reviewed_source)
print(check_contract_vacuity(frozen, reviewed_source).ok)  # False for `requires false`
evaluation = evaluate_candidate(proposal, frozen_contract=frozen)
print(evaluation.verdict, evaluation.feedback)
```

`evaluation.feedback` is safe to show to a model: it holds only path-free
Dafny diagnostics and fixed messages. Raw tool output stays in the record.
`check_contract_vacuity` replaces the method body with `assert false;`; if
that verifies, the precondition can never hold and the contract is rejected.

## Agents

Each agent makes exactly one model call per `propose` and returns an
`AgentResult` with a status (`proposed`, `malformed`, `empty`,
`provider_unavailable` or `provider_rejected`), the parsed response and a
call summary without message bodies. Agents never see file paths, benchmark
names, manifest labels or reference sources.

### Translator

`TranslatorAgent` turns English requirements and a required method signature
into a complete Dafny program with a contract and an implementation. The
signature comes from `benchmarks/<id>/signature.dfy`, which holds only the
method header. `check_translation` runs the integrity check, the signature
and single-method checks, and `freeze_specification`, in that order.

A translated program that verifies is **verified against the contract the
model wrote**. Whether that contract matches the requirements is a separate
result. `dafny_agents.evaluation.contract_adequacy` compares it with the
reference contract using one Dafny lemma per property (input domain covered,
not too weak, not too strong) plus a syntactic frame check. It is
evaluator-only and never feeds a prompt. Outside evaluation, a contract
counts as reviewed only when a human approves its frozen `sha256`.

### Prover

`ProverAgent` adds proof annotations to a program that is believed correct
but does not verify. It sees the frozen contract, the candidate as
`candidate.dfy`, Dafny's path-free diagnostics and earlier attempts. It may
only add, remove or edit loop `invariant` and `decreases` clauses and add
`assert e;` statements, so check each proposal with the original as the
executable reference:

```python
from dafny_agents.agents import AgentInput, ProverAgent, diagnostics_view, evaluate_candidate

agent = ProverAgent(provider)  # diagnostic_hints=True adds category hints (experimental)
result = agent.propose(AgentInput(None, None, source, frozen,
                                  diagnostics=diagnostics_view(outcome, source)))
evaluation = evaluate_candidate(result.response.program, frozen_contract=frozen,
                                preserve_executable_of=source)
```

Any change to an executable statement is rejected as `executable_changed`.

### Corrector

`CorrectorAgent` diagnoses a failing candidate and repairs it under the frozen
contract. It is the only agent that may change executable code. It sees the
contract (authoritative), the optional requirements, the candidate, Dafny
diagnostics and up to three failing fuzz cases, each with its exact
arguments, the observed result and the oracle's rule in words from
`dafny_agents.oracles.ORACLE_RULES`. It returns a diagnosis
(`implementation_bug`, `missing_proof_annotation`, `both` or
`contract_suspect`), an explanation and a complete program. The program may
be left out only for `contract_suspect`, which is reported for human review
and never counts as success.

```python
from dafny_agents.agents import AgentInput, CorrectorAgent, FuzzFailureView, evaluate_candidate
from dafny_agents.oracles import ORACLE_RULES

agent = CorrectorAgent(provider, max_fuzz_failures=3)
failure = FuzzFailureView((1, 2), 1, "wrong_result", ORACLE_RULES["max_integer"])
result = agent.propose(AgentInput(requirements, None, source, frozen,
                                  diagnostics=views, fuzz_failures=(failure,)))
if result.response and result.response.program is not None:
    evaluation = evaluate_candidate(result.response.program, frozen_contract=frozen)
```

The benchmark ID only selects the rule text; it never reaches the prompt.

## Agent pipeline

`dafny_agents.pipeline` runs the Translator, Prover and Corrector inside a
budget, under the safeguards above and, only when execution is allowed, the
fuzzer. `run_repair(source, provider=..., config=PipelineConfig(...))`
repairs a program under its own frozen contract; `run_translate(requirements,
signature, ...)` writes one from requirements. A verification failure goes to
the Prover first, then to the Corrector; a fuzzing failure goes straight to
the Corrector with the failing cases. A proposal replaces the current program
only when it stays within the safeguards and parses, resolves and reaches
Dafny.

A contract counts as reviewed only when an approval matches its frozen
`sha256`. Without one, the best status is `VERIFIED_UNREVIEWED_CONTRACT`.

| Status | Meaning |
| --- | --- |
| `VERIFIED_AND_TESTED` | Verified under a reviewed contract, safeguards passed, fuzzing passed |
| `VERIFIED_UNTESTED` | The same, but execution was not allowed or fuzzing was unavailable |
| `VERIFIED_UNREVIEWED_CONTRACT` | Verified, but nobody approved the contract |
| `VERIFIED_BUT_WRONG` | Verified, but fuzzing found oracle failures: the contract is too weak |
| `NEEDS_CONTRACT_REVIEW` | The Corrector reported that the contract cannot be met |
| `BUDGET_EXHAUSTED` | Attempts, tokens or time ran out; the best attempt is recorded |
| `PROVIDER_FAILURE` | The provider failed and its one retry failed too, or it rejected the request |
| `INPUT_REJECTED` | The input cannot be frozen, fails integrity, or has a vacuous contract |
| `CONTRACT_REJECTED_BY_REVIEWER` | A person declined the frozen contract |
| `EVALUATION_ERROR` | The fuzzing harness itself failed; not a model failure |

Every run writes `build/agent-runs/<UTC timestamp>-<id>/` with `run.json`,
`steps.jsonl`, `calls.jsonl` (full model messages and responses),
`candidates/`, `final.dfy` and `approvals.jsonl`. Files are never
overwritten, and `dafny_agents.pipeline.replay(run_dir)` checks a run
directory without model calls.

### Running the pipeline

```bash
python scripts/run_agents.py repair benchmarks/array_max/buggy.dfy --oracle array_max --execute --approve-spec
python scripts/run_agents.py translate --requirements benchmarks/array_max/requirements.md \
    --signature benchmarks/array_max/signature.dfy --oracle array_max --execute
python scripts/run_agents.py evaluate --suite all --repetitions 3 --execute --output build/agent-eval/first
```

LLM settings come from the `LLM_*` variables, then `.env`. Programs written by
a model are compiled and run only with `--execute`; there is no sandbox, so
use it only on a machine where that is acceptable. A contract is reviewed
through `--approve-spec` (interactive terminal only), a matching
`--approvals FILE` entry, or, in `evaluate`,
`evaluation/agents/reviewed_contracts.json`, which a person writes with
`python evaluation/agents/review_contracts.py --reviewer "<name>"`. The exit
code is 0 for a verified status, 1 otherwise and 2 for a usage or
configuration error. See [evaluation/agents/README.md](evaluation/agents/README.md)
for the evaluation table and how to replay a suite.

