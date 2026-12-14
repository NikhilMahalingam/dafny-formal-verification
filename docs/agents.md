# Agent reference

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
#OpenAI
LLM_BASE_URL=https://api.openai.com/v1
LLM_MODEL=gpt-4.1-mini
LLM_THINKING=provider_default

#Local Ollama (any non-empty key works)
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
print(check_contract_vacuity(frozen, reviewed_source).ok)  #False for `requires false`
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

agent = ProverAgent(provider)  #diagnostic_hints=True adds category hints (experimental)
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
configuration error. See [evaluation/agents/README.md](../evaluation/agents/README.md)
for the evaluation table and how to replay a suite.
