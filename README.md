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
Linux. The tests require no Dafny installation or API key.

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

### Verify a file from Python

With the Python package installed and Dafny on `PATH`, run from the repository
root:

```python
from dafny_agents.verification import verify_file

result = verify_file("benchmarks/max_integer/verified.dfy", timeout=60)
print(result.exit_code, result.elapsed_seconds)
print(result.stdout, end="")
```

`verify_file` accepts a string or path object and can verify files outside the
benchmark suite. It returns Dafny's exit code and unparsed `stdout` and
`stderr`. The timeout defaults to 60 seconds. A timeout sets `timed_out` and
retains any partial output. A missing source or launch failure sets `error`.
In both cases, `exit_code` is `None`.

Use `verify_file_structured` when you need a status and diagnostics:

```python
from dafny_agents.verification import verify_file_structured

outcome = verify_file_structured("benchmarks/max_integer/verified.dfy")
print(outcome.status, outcome.verified_count, outcome.error_count)
```

This interface uses Dafny 4.11's `--json-output`. The outcome includes
`raw` for the original process result, including both output streams.
Diagnostics retain Dafny's one-based lines and zero-based columns.
Unrecognized or ambiguous results have status `UNKNOWN`. A proof failure
reports what Dafny could not prove and does not determine the underlying cause.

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

## Benchmark plans

The custom benchmarks will support development, logic repair, fuzzing, and
end-to-end evaluation. See the [benchmark guide](benchmarks/README.md) for
the oracles, manifest, and planned separation of agent inputs from ground truth.

DafnyBench will help scale experiments in proof annotation generation and
proof repair. Its integration will be handled in a separate future task.

## Future LLM configuration

`.env.example` lists placeholders for future LLM configuration. The current
scaffold needs no credentials and does not read an environment file. When this
configuration is needed, use a local `.env` file, which Git ignores.
