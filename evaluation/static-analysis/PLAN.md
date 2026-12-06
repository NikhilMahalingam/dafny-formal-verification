# Array maximum evaluation plan

## Deliverable

Produce a reproducible comparison of Dafny verification, GCC static analysis, and oracle-based runtime testing for the final presentation and report. Work on `evaluation/static-analysis` from team baseline `75c10c9`. Keep the experiment under `evaluation/static-analysis/` and use the existing benchmark and package interfaces. The experiment can run before the repair agent is available. [Course project description](https://courseworks2.columbia.edu/courses/251671/pages/projectdescription?module_item_id=3727063)

Claude Code ran `claude-opus-5-5` for a scope review and an execution review on December 6. The execution review recommended a pinned input corpus, an analyzer-visible concrete caller, a separate runtime driver, and explicit criteria for the expected failures. The plan uses GCC's structured JSON diagnostics and links the actual analyzed C objects for the defined variants. Both choices were checked against GCC 15.2.0 on WSL.

## Files and C fixture design

| Path under `evaluation/static-analysis/` | Purpose |
| --- | --- |
| `array_max.c` | One C port of the verified scan. Keep an externally visible probe in the same translation unit. It calls the scan with a stack array `{1, 3, 10}` and length 3. |
| `c_driver.c` | Read one array as decimal arguments, call `array_max`, and print one decimal integer. Parse with `strtol` and reject bad tokens, out-of-domain values, and invalid lengths. |
| `inputs.json` | Ordered arrays and generator provenance. Generate once from `generate_inputs("array_max", random_count=12, seed=42)`, then append `[1, 3, 10]` if absent. The pinned baseline yields 9 edge cases, 12 seeded cases, and the added witness, for 22 cases. |
| `run_comparison.py` | Validate inputs, generate the C variants and Dafny bounds control, run the tools, evaluate the results, and write evidence. |
| `README.md` | Record the replay command, the C-to-Dafny mapping, and how to interpret the results. |

Use `int array_max(const int *values, int length)` for the shared C function. Match the initial element, scan start at 1, loop bound, comparison, and returned value. The valid domain is nonempty arrays of length 1–50 with elements in `[-100, 100]` and a C buffer containing at least `length` elements. The scan performs no arithmetic on the elements. The runtime driver derives length from the argument count. The concrete probe stays in the analyzer's translation unit so GCC can see the stack buffer and its capacity. It supplies one known path for analysis. The pinned corpus supplies the runtime inputs independently.

Generate C variants in the output directory from the canonical port. For skip-last, change only the loop guard from `next < length` to `next < length - 1`. For the bounds control, change only the initial read from `values[0]` to `values[length]`. Reuse the three existing Dafny files and generate the Dafny bounds control by replacing exactly one complete initialization line in `verified.dfy`, from `maximum := values[0];` to `maximum := values[values.Length];`. Check that each replacement changes one intended line. Verify that the existing buggy Dafny file differs by its loop bound and the incomplete file differs by the removed invariant. Leave the contracts and remaining statements intact.

## Replay sequence

Run from the repository root with Python 3.12 or later, GCC 15.2.0, and Dafny 4.11.0 on `PATH`. Use the repo source on `PYTHONPATH` so the runner uses the checked-out package.

```sh
PYTHONPATH="$PWD/src" python3 evaluation/static-analysis/run_comparison.py \
  --output-dir build/static-analysis
```

1. **Preflight.** Check availability and record versions, the reference commit, the actual checkout commit, source hashes, and exact commands. Validate the pinned corpus and witness before launching tools. Use argument lists, `LC_ALL=C`, and bounded timeouts. Use a fresh output directory for each replay.
2. **Analyze C.** Compile the verified and skip-last sources to their own object files. Use the same flags for the bounds control, with `-o /dev/null` so it produces no linkable object. Save stderr and exit status. Parse GCC's JSON diagnostic list and classify `kind` and `option` separately from the process exit code. The known bounds warning has `kind: warning` and `option: -Wanalyzer-out-of-bounds`. A GCC exit code of 0 can accompany that warning.
3. **Verify Dafny.** Call `verify_file_structured(source, timeout=60)` for all four rows. Save `outcome.status`, diagnostics with their categories and source locations, and `outcome.raw` exit code and streams. The API uses `dafny verify --json-output`.
4. **Run the defined variants.** Link `c_driver.c` with the exact objects that GCC analyzed for the verified and skip-last scans. Only those two objects enter the link step. Build each of the three defined Dafny programs once with `compile_file(source, output_root, timeout=60)`, then call `execute_program(compiled, "ArrayMax", (list(values),), timeout=5)` for each array. Use only `COMPILED` and `EXECUTED` results as successful build and execution evidence. The Dafny runtime build skips proof checking so the proof-rejected variants can still be sampled. The bounds control is verify-only in Dafny and compile-only in C.
5. **Check the oracle and write evidence.** Record the expected `max(values)`, each actual value, and `check_array_max(values, actual)` for all defined runs. Compare C and Dafny actual values case by case for the matching variants. Compare the incomplete Dafny variant with the verified C outputs, with its own Dafny execution of every input. Write the results before returning a nonzero exit code for an expectation mismatch or infrastructure error.

Use these GCC analysis flags for the reference replay.

```sh
gcc -std=c17 -O0 -fanalyzer -Wanalyzer-out-of-bounds \
  -fdiagnostics-format=json -fdiagnostics-color=never -fdiagnostics-show-option \
  -c "$variant_source" -o "$variant_object"
```

## Expected results and acceptance

| Case | Dafny verification | GCC analysis of C port | Oracle and parity checks |
| --- | --- | --- | --- |
| Verified scan | `VERIFIED` | Compile succeeds with zero warnings. | Every sample agrees with the oracle. Both languages return 10 on the witness. |
| Skip-last scan | `VERIFICATION_FAILED` with a `postcondition` diagnostic. | Compile succeeds with zero warnings. | Both languages agree on each output and return 3 on the witness where the expected answer is 10. Other corpus mismatches are recorded. |
| Missing invariant | `VERIFICATION_FAILED` with a `postcondition` diagnostic. | Reuse the verified C row because the executable scan is the same. | Run Dafny independently on every case. Every sample agrees with the oracle and the verified C outputs. |
| One-past-end control | `VERIFICATION_FAILED` with a `bounds` diagnostic at the changed read. | Compile succeeds and emits `-Wanalyzer-out-of-bounds`. | `NOT_RUN` in both languages. |

The existing skip-last and missing-invariant variants produce the same top-level Dafny diagnostic. Their source differences and runtime behavior distinguish the cases. Preserve process and tool statuses separately from test outcomes so a timeout, build error, parse error, or absent diagnostic cannot satisfy an expected finding. A replay passes when all observed results match the table, including the intentional failures. If GCC emits any additional diagnostic, preserve it even where the expected finding is present.

Write `results.json` for the stable per-case results and `summary.md` for the four-row report table. Keep versions, exact commands, durations, source hashes, and commit IDs in `run.json`, and raw tool output and generated fixtures under the selected ignored `build/` directory. Replay twice from a clean checkout of the eventual implementation commit and compare stable results. The report should distinguish proof under the Dafny contract, GCC findings for the manually matched C source and concrete probe, and correctness on the finite runtime corpus.

## Work sequence

1. **Implementation session.** Build the C port and driver and generate the checked mutations. Reproduce the bounds diagnostics and obtain the two C witness outputs. Wire the runner using the existing Dafny APIs.
2. **Evidence session before the presentation.** Run the clean replays, check the matrix, and build one slide around the shared bounds finding, the skip-last witness, and the missing-invariant result. Keep the project report focused on the property each technique checked.
3. **Report target December 16.** Write up the method, results, and C translation assumptions for the December 18 deadline. If the core work is complete, optionally add the `max + 1` comparison with the full and weakened Dafny contracts, using the same independent oracle.
