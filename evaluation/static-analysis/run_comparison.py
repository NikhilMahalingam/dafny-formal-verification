"""Replay the ArrayMax proof, compiler analysis, and runtime comparison."""

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path

import dafny_agents
from dafny_agents._dafny_process import run_process
from dafny_agents.fuzzing.compiler import CompilationStatus, compile_file
from dafny_agents.fuzzing.executor import execute_program
from dafny_agents.oracles import check_array_max
from dafny_agents.verification.diagnostics import VerificationOutcome, verify_file_structured

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
BENCHMARK = REPO / "benchmarks" / "array_max"
REFERENCE = "75c10c907deef245076cf1ded8c0d2fc17101817"
WITNESS = [1, 3, 10]
TITLES = {
    "verified": "Verified scan",
    "skip_last": "Skip-last scan",
    "missing_invariant": "Missing invariant",
    "one_past_end": "One-past-end control",
}
GCC_FLAGS = [
    "-std=c17", "-O0", "-fanalyzer", "-Wanalyzer-out-of-bounds",
    "-fdiagnostics-format=json", "-fdiagnostics-color=never", "-fdiagnostics-show-option",
]
DEFINED = ("verified", "skip_last", "missing_invariant")


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def process_ok(raw):
    return raw.exit_code == 0 and not raw.timed_out and raw.error is None


class Evidence:
    def __init__(self, output):
        self.output = output
        self.commands = []
        self.run = {"steps": {}}
        sys.addaudithook(self.capture_command)

    def capture_command(self, event, arguments):
        if event == "subprocess.Popen":
            _, argv, cwd, _ = arguments
            self.commands.append({"argv": list(argv), "cwd": os.fsdecode(cwd or Path.cwd())})

    def invoke(self, name, tool, *args, timeout=60, **kwargs):
        first_command = len(self.commands)
        result = tool(*args, timeout=timeout, **kwargs)
        raw = result.raw if isinstance(result, VerificationOutcome) else result
        log = self.output / "raw" / name
        log.parent.mkdir(parents=True, exist_ok=True)
        streams = {}
        for stream in ("stdout", "stderr"):
            path = log.with_suffix(f".{stream}")
            path.write_bytes(getattr(raw, stream).encode("utf-8", errors="surrogateescape"))
            streams[stream] = path.relative_to(self.output).as_posix()
        step = {
            "commands": self.commands[first_command:],
            "timeout_seconds": timeout,
            "elapsed_seconds": raw.elapsed_seconds,
            "exit_code": raw.exit_code,
            "timed_out": raw.timed_out,
            "error": raw.error,
            **streams,
        }
        if hasattr(result, "status"):
            step["tool_status"] = result.status
        self.run["steps"][name] = step
        return result

    def command(self, name, argv, *, timeout=60):
        return self.invoke(name, run_process, argv, timeout=timeout, tool_name=argv[0])


def preflight(evidence):
    run = evidence.run
    package = Path(dafny_agents.__file__).resolve()
    if not package.is_relative_to(REPO / "src"):
        raise ValueError("Use PYTHONPATH=$PWD/src to load this checkout's package")
    run["package"] = package.relative_to(REPO).as_posix()
    run["reference_commit"] = REFERENCE
    run["lc_all"] = os.environ["LC_ALL"]
    run["versions"] = {"python": sys.version, "python_executable": sys.executable}
    head = evidence.command("preflight/commit", ["git", "rev-parse", "HEAD"], timeout=10)
    if not process_ok(head):
        raise ValueError("Cannot identify the checkout commit")
    run["checkout_commit"] = head.stdout.strip()
    status = evidence.command(
        "preflight/status", ["git", "status", "--porcelain", "--untracked-files=all"], timeout=10,
    )
    if not process_ok(status):
        raise ValueError("Cannot check checkout status")
    run["checkout_clean"] = not status.stdout
    sources = [path for path in HERE.iterdir() if path.is_file()]
    sources.extend(BENCHMARK.glob("*.dfy"))
    sources.extend((REPO / "src" / "dafny_agents").rglob("*.py"))
    run["source_sha256"] = {
        path.relative_to(REPO).as_posix(): sha256(path) for path in sorted(sources)
    }

    gcc = evidence.command("preflight/gcc", ["gcc", "--version"], timeout=10)
    dafny = evidence.command("preflight/dafny", ["dafny", "--version"], timeout=10)
    run["versions"].update(gcc=gcc.stdout.strip(), dafny=dafny.stdout.strip())
    if not process_ok(gcc) or not re.search(r"\b15\.2\.0\b", gcc.stdout.split("\n", 1)[0]):
        raise ValueError("The reference replay requires GCC 15.2.0 on PATH")
    if not process_ok(dafny) or not re.fullmatch(r"4\.11\.0(?:\+[^\n]+)?\s*", dafny.stdout):
        raise ValueError("The reference replay requires Dafny 4.11.0 on PATH")


def load_inputs():
    corpus = json.loads((HERE / "inputs.json").read_text(encoding="utf-8"))
    expected_provenance = {
        "function": "dafny_agents.fuzzing.input_generator.generate_inputs",
        "reference_commit": REFERENCE[:7],
        "random_count": 12,
        "seed": 42,
        "edge_count": 9,
        "appended_witness": WITNESS,
    }
    if (
        not isinstance(corpus, dict)
        or corpus.get("benchmark") != "array_max"
        or corpus.get("generator") != expected_provenance
    ):
        raise ValueError("Unexpected ArrayMax corpus provenance")

    inputs = corpus.get("inputs")
    if not isinstance(inputs, list) or len(inputs) != 22:
        raise ValueError("Expected 22 ordered ArrayMax inputs")
    for case, values in enumerate(inputs, 1):
        if (
            not isinstance(values, list) or not 1 <= len(values) <= 50
            or any(type(value) is not int or not -100 <= value <= 100 for value in values)
        ):
            raise ValueError(f"ArrayMax input {case} is outside the declared domain")
    if inputs[-1] != WITNESS or len({tuple(values) for values in inputs}) != 22:
        raise ValueError("Expected 22 distinct arrays with the witness in the final position")
    return inputs


def change_line(source, before, after=None):
    lines = source.splitlines(keepends=True)
    if lines.count(before + "\n") != 1:
        raise ValueError(f"Expected exactly one complete line reading {before!r}")
    index = lines.index(before + "\n")
    lines[index:index + 1] = [] if after is None else [after + "\n"]
    return "".join(lines), index + 1


def prepare_sources(evidence):
    fixtures = evidence.output / "fixtures"
    fixtures.mkdir()
    canonical = (HERE / "array_max.c").read_text(encoding="utf-8")
    skip_last, _ = change_line(
        canonical, "    for (int next = 1; next < length; ++next) {",
        "    for (int next = 1; next < length - 1; ++next) {",
    )
    out_of_bounds, _ = change_line(
        canonical, "    int maximum = values[0];", "    int maximum = values[length];",
    )
    c_sources = {}
    for row, source in (
        ("verified", canonical), ("skip_last", skip_last), ("one_past_end", out_of_bounds),
    ):
        path = fixtures / f"{row}.c"
        path.write_text(source, encoding="utf-8")
        c_sources[row] = path

    dafny_sources = {
        "verified": BENCHMARK / "verified.dfy",
        "skip_last": BENCHMARK / "buggy.dfy",
        "missing_invariant": BENCHMARK / "incomplete.dfy",
        "one_past_end": fixtures / "one_past_end.dfy",
    }
    verified = dafny_sources["verified"].read_text(encoding="utf-8")
    buggy, _ = change_line(
        verified, "  while nextIndex < values.Length", "  while nextIndex < values.Length - 1",
    )
    incomplete, _ = change_line(
        verified, "    invariant forall index :: 0 <= index < nextIndex ==> values[index] <= maximum",
    )
    for row, expected in (("skip_last", buggy), ("missing_invariant", incomplete)):
        if dafny_sources[row].read_text(encoding="utf-8") != expected:
            raise ValueError(f"Dafny {row} differs from the approved one-line change")
    bounds, bounds_line = change_line(
        verified, "  maximum := values[0];", "  maximum := values[values.Length];",
    )
    dafny_sources["one_past_end"].write_text(bounds, encoding="utf-8")
    evidence.run["fixture_sha256"] = {
        path.relative_to(evidence.output).as_posix(): sha256(path)
        for path in sorted(fixtures.iterdir())
    }
    return c_sources, dafny_sources, bounds_line


def gcc_diagnostics(stderr):
    diagnostics = json.loads(stderr)
    if not isinstance(diagnostics, list):
        raise ValueError("expected a diagnostic list")

    def flatten(items):
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("kind"), str):
                raise ValueError("diagnostic lacks a kind")
            option = item.get("option")
            children = item.get("children", [])
            if (option is not None and not isinstance(option, str)) or not isinstance(children, list):
                raise ValueError("diagnostic has an invalid option or children")
            yield {"kind": item["kind"], "option": option}
            yield from flatten(children)

    return list(flatten(diagnostics))


def analyze_c(evidence, rows, sources, failures):
    objects = evidence.output / "objects"
    objects.mkdir()
    analyzed = {}
    for row, source in sources.items():
        target = Path(os.devnull) if row == "one_past_end" else objects / f"{row}.o"
        raw = evidence.command(
            f"gcc-analysis/{row}",
            ["gcc", *GCC_FLAGS, "-c", str(source), "-o", str(target)],
        )
        analysis = {"exit_code": raw.exit_code, "diagnostics": None, "status": "PROCESS_ERROR"}
        rows[row]["gcc_analysis"] = analysis
        try:
            analysis["diagnostics"] = gcc_diagnostics(raw.stderr)
        except (ValueError, RecursionError) as exc:
            failures.append(f"GCC {row} diagnostic parse failed: {exc}")
        if not process_ok(raw):
            failures.append(f"GCC {row} analysis process failed")
            continue
        if row != "one_past_end":
            if not target.is_file():
                failures.append(f"GCC {row} produced no object file")
                continue
            analyzed[row] = (target, sha256(target))
        analysis["status"] = "ANALYZED" if analysis["diagnostics"] is not None else "PARSE_ERROR"
    evidence.run["analyzed_object_sha256"] = {
        path.relative_to(evidence.output).as_posix(): digest for path, digest in analyzed.values()
    }
    rows["missing_invariant"]["gcc_analysis"] = {"reused_from": "verified"}
    return analyzed


def verify_dafny(evidence, rows, sources):
    for row, source in sources.items():
        outcome = evidence.invoke(f"dafny-verify/{row}", verify_file_structured, source)
        rows[row]["dafny_verification"] = {
            "status": outcome.status,
            "exit_code": outcome.raw.exit_code,
            "verified_count": outcome.verified_count,
            "error_count": outcome.error_count,
            "diagnostics": [
                {
                    "category": item.category, "source": item.source,
                    "file": Path(item.filename).name if item.filename else None,
                    "line": item.line, "column": item.column, "message": item.message,
                }
                for item in outcome.diagnostics
            ],
        }


def sample(values, status, actual=None):
    return {
        "status": status,
        "actual": actual,
        "oracle_matches": check_array_max(values, actual) if status == "EXECUTED" else None,
    }


def run_defined(evidence, rows, dafny_sources, analyzed, failures):
    binaries = evidence.output / "bin"
    binaries.mkdir()
    for row, (obj, digest) in analyzed.items():
        executable = binaries / row
        link = evidence.command(
            f"c-link/{row}",
            ["gcc", "-std=c17", "-O0", str(HERE / "c_driver.c"), str(obj), "-o", str(executable)],
        )
        if not process_ok(link) or not executable.is_file() or sha256(obj) != digest:
            failures.append(f"C {row} link with the analyzed object failed")
            continue
        for case in rows[row]["cases"]:
            values = case["input"]
            raw = evidence.command(
                f"c-execute/{row}/{case['id']:02}",
                [str(executable), *map(str, values)], timeout=5,
            )
            if process_ok(raw) and re.fullmatch(r"-?[0-9]{1,10}\n", raw.stdout):
                case["c"] = sample(values, "EXECUTED", int(raw.stdout))
            else:
                case["c"] = sample(values, "TIMEOUT" if raw.timed_out else "EXECUTION_ERROR")

    for row in DEFINED:
        compiled = evidence.invoke(
            f"dafny-build/{row}", compile_file,
            dafny_sources[row], evidence.output / "dafny-builds" / row,
        )
        rows[row]["dafny_build"] = compiled.status
        if compiled.status is not CompilationStatus.COMPILED:
            continue
        for case in rows[row]["cases"]:
            values = case["input"]
            result = evidence.invoke(
                f"dafny-execute/{row}/{case['id']:02}", execute_program,
                compiled, "ArrayMax", (list(values),), timeout=5,
            )
            case["dafny"] = sample(values, result.status, result.returned_value)

    for row in DEFINED:
        c_row = "verified" if row == "missing_invariant" else row
        for case, c_case in zip(rows[row]["cases"], rows[c_row]["cases"], strict=True):
            if row == "missing_invariant":
                case["c"] = {**c_case["c"], "reused_from": "verified"}
            if case["dafny"]["status"] == case["c"]["status"] == "EXECUTED":
                case["parity"] = case["dafny"]["actual"] == case["c"]["actual"]


def check_expectations(rows, bounds_line, failures):
    for row, result in rows.items():
        verification = result["dafny_verification"]
        diagnostics = verification["diagnostics"]
        if row == "verified":
            if verification["status"] != "VERIFIED":
                failures.append("Dafny did not verify the correct scan")
        else:
            expected = "bounds" if row == "one_past_end" else "postcondition"
            if verification["status"] != "VERIFICATION_FAILED" or not any(
                item["category"] == expected and (
                    row != "one_past_end"
                    or (item["file"] == "one_past_end.dfy" and item["line"] == bounds_line)
                )
                for item in diagnostics
            ):
                failures.append(f"Dafny {row} lacks the expected {expected} failure")

        if row != "missing_invariant":
            analysis = result["gcc_analysis"]
            if analysis["status"] == "ANALYZED":
                warnings = [
                    item["option"] for item in analysis["diagnostics"] if item["kind"] == "warning"
                ]
                if row == "one_past_end":
                    if "-Wanalyzer-out-of-bounds" not in warnings:
                        failures.append("GCC one-past-end analysis lacks the expected bounds warning")
                elif warnings:
                    failures.append(f"GCC {row} produced unexpected warnings: {warnings}")
                if any(item["kind"] in ("error", "fatal error") for item in analysis["diagnostics"]):
                    failures.append(f"GCC {row} reported an error diagnostic")

        if row == "one_past_end":
            continue
        if result["dafny_build"] != "COMPILED":
            failures.append(f"Dafny {row} runtime build failed")
        for case in result["cases"]:
            if case["parity"] is not True:
                failures.append(f"{row} input {case['id']} lacks matching successful executions")
            if row in ("verified", "missing_invariant") and any(
                case[language]["oracle_matches"] is not True for language in ("c", "dafny")
            ):
                failures.append(f"{row} input {case['id']} lacks two oracle matches")

        witness = result["cases"][-1]
        expected_actual = 3 if row == "skip_last" else 10
        if any(witness[language]["actual"] != expected_actual for language in ("c", "dafny")):
            failures.append(f"{row} did not return {expected_actual} in both languages on the witness")


def summarize(results):
    rows = results["rows"]
    lines = [
        "# ArrayMax comparison", "", f"Replay **{results['status']}**.", "",
        "| Case | Dafny verification | GCC static analysis | Oracle and parity |",
        "| --- | --- | --- | --- |",
    ]
    for row, result in rows.items():
        verification = result.get("dafny_verification")
        proof = "Not reached"
        if verification is not None:
            kinds = sorted({d["category"] for d in verification["diagnostics"]})
            proof = f"`{verification['status']}`"
            if kinds:
                proof += f" ({', '.join(kinds)})"

        analysis = result.get("gcc_analysis")
        gcc = "Not reached"
        if analysis is not None:
            if "reused_from" in analysis:
                gcc = "Verified C analysis reused (same scan)"
            elif analysis["status"] != "ANALYZED":
                gcc = f"`{analysis['status']}` (exit {analysis['exit_code']})"
            else:
                warnings = [
                    item["option"] or "unlabelled warning"
                    for item in analysis["diagnostics"] if item["kind"] == "warning"
                ]
                gcc = ", ".join(f"`{warning}`" for warning in warnings) or "0 warnings"
                gcc += f" (exit {analysis['exit_code']})"

        runtime = "Not reached"
        if row == "one_past_end":
            runtime = "`NOT_RUN` in both languages"
        elif cases := result.get("cases"):
            c_matches = sum(case["c"]["oracle_matches"] is True for case in cases)
            dafny_matches = sum(case["dafny"]["oracle_matches"] is True for case in cases)
            parity = sum(case["parity"] is True for case in cases)
            witness = cases[-1]
            runtime = (
                f"C {c_matches}/{len(cases)} and Dafny {dafny_matches}/{len(cases)} oracle matches. "
                f"{parity}/{len(cases)} outputs agree. Witness C {witness['c']['actual']}, "
                f"Dafny {witness['dafny']['actual']}, expected {witness['expected']}."
            )
        lines.append(f"| {TITLES[row]} | {proof} | {gcc} | {runtime} |")

    lines.extend([
        "",
        "Dafny checked the benchmark contract. GCC analyzed a manually matched C scan with a",
        "concrete caller in the same translation unit. The runtime counts cover the pinned corpus.",
    ])
    if results["failures"]:
        lines.extend(["", "## Replay failures", ""])
        lines.extend(f"- {failure}" for failure in results["failures"])
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args()
    if Path.cwd() != REPO or os.name != "posix":
        parser.error("Run from the repository root on Linux")
    output = args.output_dir.resolve()
    if REPO / "build" not in output.parents:
        parser.error("--output-dir must name a fresh directory under build/")
    try:
        output.mkdir(parents=True, exist_ok=False)
    except OSError as exc:
        parser.error(str(exc))

    os.environ["LC_ALL"] = "C"
    evidence = Evidence(output)
    rows = {row: {} for row in TITLES}
    rows["one_past_end"]["runtime"] = {"c": "NOT_RUN", "dafny": "NOT_RUN"}
    failures = []
    try:
        inputs = load_inputs()
        preflight(evidence)
        for row in DEFINED:
            rows[row]["cases"] = [
                {
                    "id": index, "input": values, "expected": max(values),
                    "c": sample(values, "NOT_RUN"), "dafny": sample(values, "NOT_RUN"),
                    "parity": None,
                }
                for index, values in enumerate(inputs, 1)
            ]
        c_sources, dafny_sources, bounds_line = prepare_sources(evidence)
        analyzed = analyze_c(evidence, rows, c_sources, failures)
        verify_dafny(evidence, rows, dafny_sources)
        run_defined(evidence, rows, dafny_sources, analyzed, failures)
        check_expectations(rows, bounds_line, failures)
    except (OSError, ValueError, RecursionError) as exc:
        failures.append(f"Replay infrastructure error: {exc}")

    results = {"status": "FAIL" if failures else "PASS", "failures": failures, "rows": rows}
    write_json(output / "run.json", evidence.run)
    write_json(output / "results.json", results)
    (output / "summary.md").write_text(summarize(results), encoding="utf-8")
    print(f"{results['status']}: {output / 'summary.md'}")
    return int(bool(failures))


if __name__ == "__main__":
    sys.exit(main())
