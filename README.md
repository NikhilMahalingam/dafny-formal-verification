# Does Dafny feedback help a model solve programming problems?

A model that fails on its first answer might succeed just by trying again.
This prototype compares retries **with and without feedback**, separately for
each model. Start with the three [local problems](benchmarks/README.md) or
[prepare DafnyBench](benchmarks/README.md#dafnybench) for a larger repair experiment.

## Run without an API key

Use Python 3.12+ and [Dafny 4.11.0](https://github.com/dafny-lang/dafny/releases/tag/v4.11.0).
The CLI checks PATH first, then `build/dafny411/dafny/` inside the project.
From the repository root in PowerShell, run

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python main.py check array_max --execute
python main.py check array_max --variant buggy --execute
python main.py check array_max --variant incomplete --execute
```

On Linux use `source .venv/bin/activate` for activation. The default variant
should verify and pass its tests. The buggy version skips the last element,
so `[-100, 100]` returns -100. The incomplete version passes those inputs but
Dafny needs another invariant. Both failures intentionally exit with code 1.

Use `python -m pytest -q` to test the prototype. The tests use scripted model
answers. The integration tests skip if Dafny is missing from PATH.

## Scale up with DafnyBench

The optional importer checks pairs from the [DafnyBench dataset](https://github.com/sun-wendy/DafnyBench).
It keeps methods whose original proof passes and whose stripped version
fails verification with the same executable code. These tasks require
proof edits only. Six methods also support injected implementation bugs.

```sh
python prepare_dafnybench.py --download --execute
python main.py check Clover_cal_sum --dafnybench --variant incomplete --execute
python main.py check Clover_cal_sum --dafnybench --variant buggy --execute
```

Preparation with `--execute` runs the six curated methods and their variants
without a sandbox. Omit it to prepare proofs only. See the [selection rules
and observed results](benchmarks/README.md#dafnybench).

## Try a model

For local experiments, [small-models.json](small-models.json) defines
`coder15`, `coder3`, `coder7` and `llama3`. With Ollama running, try

```powershell
ollama pull qwen2.5-coder:3b
python main.py translate max_integer --profiles small-models.json --model coder3
```

The same `--profiles small-models.json` option works with `evaluate.py`.

[models.json](models.json) contains example profiles for OpenAI Responses,
Anthropic Messages and Chat Completions endpoints (DeepSeek, Gemini and local
Ollama). Check the model ID against the models available to your account.
To compare two models from one provider, copy its profile under another name
and change `model`. You can pass a separate file with `--profiles`.

For a hosted model, copy `.env.example` to `.env` and fill in only the keys you
need. A model call sends the problem and, for guided retries, candidate code
and feedback to the configured endpoint. Hosted calls may incur charges.

```sh
python main.py translate max_integer --model openai
python main.py repair array_max --variant incomplete --model local
```

The local profile expects a running server and the listed model installed.
Both commands print the final candidate. The default is verification only.
**Use `--execute` only in an isolated environment where you trust the code.**
It compiles and runs candidates even when their proofs fail. The worker
process has your account's permissions.

## Compare models

Start with one problem and two calls per strategy. This example makes at
most six requests across both models.

```sh
python evaluate.py --models openai deepseek --benchmark array_max --attempts 2 --output build/pilot.jsonl
```

For a larger run, omit `--benchmark`. Choose one task at a time with
`--task translate` (default), `--task buggy` or `--task incomplete`.

```sh
python evaluate.py --models openai deepseek anthropic --task buggy --attempts 3 --repeats 5 --output build/repairs.jsonl
```

The larger example can make up to 225 requests. Each model gets the same
problems and call limit. For every problem and repetition, both strategies
share the same first answer and stop at the first success.

- **Independent** repeats the original prompt without prior answers.
- **Guided** sends the previous answer and up to four diagnostics. The
  Prover can edit proof annotations only. The Corrector can change the
  implementation after a failed proof attempt or a concrete test failure.

The verifier checks the fixed contract and the target method's proof result.
With `--execute`, passing also requires passing the Python oracle. Each pair
uses identical edge cases and random inputs (`--cases 10 --seed 42` by
default, seed incremented per repetition). The seed controls test inputs,
not model sampling.

### Compare proof repair and bug repair

Use separate output files. The first run caps the pilot at six proof tasks.
The second tests the same six methods with injected bugs. At two attempts,
each command uses at most 36 requests across the two models.

```sh
python evaluate.py --dafnybench --task incomplete --limit 6 --attempts 2 --models openai deepseek --output build/proofs.jsonl
python evaluate.py --dafnybench --task buggy --execute --attempts 2 --models openai deepseek --output build/bugs.jsonl
```

Use `--execute` on both runs to hold test feedback constant. Omit both
`--limit` and `--execute` for the full proof subset. The imported tasks
support repair only. Each result includes the upstream test ID.

### Read the output

`first`, `independent` and `guided` count successes on completed pairs.
`gain(pp)` is 100 times (guided successes minus independent successes)
divided by completed pairs. Wins and losses count pairs where only one
strategy succeeded. A provider or tool error excludes the pair from all
three scores and appears in the errors column. Check those counts before
comparing models. The command exits nonzero for incomplete measurements.

Each JSONL row records one pair with both sequences of attempts, sources,
feedback and outcomes. Use a new output path for each run. Keep the profile
file and Git revision with your report.

The experiment controls for the number of attempts, not tokens or cost.
A deterministic endpoint may repeat the same answer. The curated tasks and filtered proof subset cannot establish a general model ranking.

The [original framework](https://github.com/NikhilMahalingam/dafny-formal-verification/tree/archive/full-framework)
is preserved separately.
