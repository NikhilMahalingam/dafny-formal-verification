# Benchmarks

Each benchmark directory holds English requirements and Dafny variants.
The [evaluation manifest](../evaluation/benchmark_manifest.json) groups
variants by benchmark ID and records each benchmark's input constraints and
Python oracle. Paths are relative to the repository root.

The oracles in [`dafny_agents.oracles`](../src/dafny_agents/oracles.py) take
Python integers or integer sequences such as lists and tuples, followed by a
candidate result. They return whether the result is correct. Invalid input
types raise `TypeError`, and an empty array for array maximum raises
`ValueError`. Booleans are excluded from integer inputs and outputs.

## Future agent inputs

Give agents the English requirements, the candidate Dafny implementation,
reviewed formal specifications, verification diagnostics, and any fuzzing
failures discovered during the current run. Present the candidate under a
neutral filename such as `candidate.dfy`, with no variant labels in paths or
prompts.

Keep the manifest and [evaluation notes](../evaluation/buggy_benchmarks.md)
outside agent inputs. The manifest records expected verification outcomes and
ground-truth classifications. The notes record observed proof and behavior
results, including injected bugs, previously documented counterexamples, and
removed proof annotations. Keep reference solutions separate from the
candidate as well. Enforcement will be added with the agent infrastructure.
