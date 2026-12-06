# Static-analysis comparison plan

## Goal

Prepare a reproducible comparison of Dafny verification, GCC static analysis, and oracle-based runtime testing for the final presentation and report. Start with array maximum, where bounds safety and the functional postcondition can be evaluated separately. Work from team `main` at `75c10c9`. The experiment uses the existing benchmark and oracle interfaces and can run before the repair agent is available. [Course project description](https://courseworks2.columbia.edu/courses/251671/pages/projectdescription?module_item_id=3727063)

## Cases

| Case | Dafny check | GCC check | Runtime evidence |
| --- | --- | --- | --- |
| Existing verified scan | Prove bounds safety and that the result is an element at least as large as every input element. | Analyze the matching C scan. | Check both implementations against the existing Python oracle. |
| Existing skip-last-element bug | Record the failed postcondition with the original contract. | Analyze the C port with the same single loop-bound change. | Replay `[1, 3, 10]`, which should expose `3` instead of `10`. |
| Existing incomplete proof | Record the failed postcondition with the invariant removed. | Reuse the verified variant's C port because both Dafny variants run the same scan. | Check the incompletely annotated Dafny program on the same inputs. |
| One-past-end positive control | In a local fixture, change only the initial read to `values[values.Length]` and record the bounds diagnostic. | Change the matching initial read to `values[n]` and analyze with a concrete caller that passes a three-element array and length three. | Analyze both control variants without executing them. |

Use the same explicit, nonempty integer-array inputs for executable C and Dafny cases. Start with the existing generator's edge cases and 12 seeded cases using seed 42, elements in `[-100, 100]`, and lengths from 1 to 50. Preserve the Dafny-to-C mapping for the initial value, loop start and bound, comparison, and return. Record the C port's assumptions about valid storage, array length, and fixed-width integers. The GCC run observes paths reachable from its harness. Dafny's result is relative to the formal contract. The oracle reports results for the sampled inputs.

## Tool choice and feasibility

Claude Code ran `claude-opus-5-5` for an independent planning review on December 6. It recommended making the required static-analysis comparison the primary contribution, with Frama-C Eva across all eight existing variants and the weak-specification example as an extension.

Start with GCC 15.2.0 and Dafny 4.11.0. A December 6 WSL smoke test used GCC `-std=c17 -O0 -fanalyzer -Wanalyzer-out-of-bounds`. The correct and skip-last C scans emitted no diagnostics. The one-past-end read emitted `-Wanalyzer-out-of-bounds` with a diagnostic path, and the matching Dafny control reported `index out of range`. These were temporary fixture checks. The recorded, clean-checkout experiment is the implementation deliverable. Treat GCC's warning coverage as an observed result for this harness and these flags. [GCC analyzer documentation](https://gcc.gnu.org/onlinedocs/gcc-15.2.0/gcc/Static-Analyzer-Options.html)

## Milestones

1. **First session.** Add the matched C fixtures and the Dafny bounds control under `evaluation/static-analysis/`. Label the source variant behind each fixture and reproduce both bounds diagnostics. Confirm the correct and skip-last scans produce the expected differing outputs on the explicit witness.
2. **Core evidence before the presentation.** Add a replay command and capture versions, flags, benchmark commit, input cases, raw diagnostics, exit codes, and observed-versus-expected outputs. Render a small result table that distinguishes bounds checks from the functional maximum property. Prepare one slide explaining the result.
3. **Optional extension after the core evidence is complete.** Replay the existing `max + 1` specification-quality case with full and weakened contracts. Check the same faulty implementation against the same independent oracle so the contract change is the only experimental variable.
4. **Dec 16 target for the report section.** Write up the method, table, and limitations for integration before the Dec 18 course deadline.

## Completion criteria

- One documented command from a clean branch checkout reproduces the four table rows and records the input domain and the tool versions.
- The correct scan agrees with the oracle on the fixed batch, and the skip-last witness is reproducible in both implementations.
- Raw diagnostics include the one-past-end finding from both tools and the observed warning status for each C scan. The one-past-end fixtures are compile- or verify-only.
- The table and report paragraph distinguish a proof of the supplied contract, a static analyzer finding, and a sampled runtime result.
- Experiment code and documentation live under `evaluation/static-analysis/`. Team package, benchmark manifest, CI, and agent implementation are outside this branch's scope.
