"""Generate one method at a time under a fixed benchmark contract."""

import json
import re
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from .fuzzing.fuzzer import BENCHMARKS, DAFNYBENCH_ORACLES, fuzz
from .llm import ModelError
from .safeguards import check_integrity, executable_fingerprint, validate_body
from .verification import VerificationStatus, verify_with_method_log


@dataclass(frozen=True)
class Problem:
    name: str
    requirements: str
    contract: str
    initial: str = ""
    proof_only: bool = False
    test_id: str | None = None

    @property
    def method(self):
        return re.match(r"method\s+([A-Za-z]\w*)", self.contract)[1]

    @classmethod
    def load(cls, name: str, variant: str = "translate"):
        folder = Path("benchmarks") / name
        contract = (folder / "signature.dfy").read_text(encoding="utf-8").strip()
        requirements = (folder / "requirements.md").read_text(encoding="utf-8").strip()
        source = "" if variant == "translate" else (folder / f"{variant}.dfy").read_text(encoding="utf-8")
        if source and not source.startswith(contract + "\n{"):
            raise ValueError("Repair input does not match the benchmark contract")
        return cls(name, requirements, contract, source)


def load_suite(path: Path | None, variant: str, name=None, *, execute=False):
    """Read a prepared subset without passing solutions or witnesses to the model."""
    if path is None:
        if name and name not in BENCHMARKS:
            raise ValueError("Unknown benchmark. For imported cases use --dafnybench")
        names = [name] if name else list(BENCHMARKS)
        if variant == "incomplete":
            names = [n for n in names if n != "max_integer"]
            if not names:
                raise ValueError("max_integer has no incomplete proof variant")
        return [Problem.load(n, variant) for n in names]

    if variant == "translate":
        raise ValueError("DafnyBench supports repair. Choose --task incomplete or --task buggy.")
    problems = []
    for line in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        if (name and name != row["name"]) or variant not in row:
            continue
        if execute and row["name"] not in DAFNYBENCH_ORACLES:
            continue
        problem = Problem(
            name=row["name"], requirements="Satisfy the given contract.",
            contract=row["contract"], initial=row[variant], test_id=row["test_id"],
            proof_only=variant == "incomplete",
        )
        if not problem.initial.startswith(problem.contract):
            raise ValueError(f"Header mismatch in {problem.name}")
        validate_body(problem.initial[len(problem.contract):])
        problems.append(problem)
    if not problems:
        raise ValueError("No matching DafnyBench cases. Check the variant, name and execution support.")
    return problems


@dataclass
class Attempt:
    role: str
    source: str
    status: str
    feedback: str = ""
    tests: int = 0

    @property
    def success(self):
        return self.status in {"verified", "verified+tested"}

    @property
    def error(self):
        return self.status in {"provider_error", "tool_error"}


def prompt(problem: Problem, role: str, previous: Attempt | None = None) -> str:
    instruction = {
        "translator": "Implement the requirements.",
        "repair": "Repair the supplied method, including any missing proof annotations.",
        "prover": "Change only invariants, decreases clauses or assertions. Keep executable code unchanged.",
        "corrector": "Fix the implementation or proof using the feedback.",
    }[role]
    text = f"""Write Dafny 4.11. {instruction}
Return only one method body including its outer braces. No Markdown, declarations
outside the body, assume statements, attributes or disabled termination checks.
Use loop invariants sufficient for Dafny to verify the postconditions.

{problem.requirements}

Fixed header:
{problem.contract}"""
    if problem.proof_only:
        text += f"\n\nOriginal method to annotate:\n{problem.initial}"
    if previous:
        text += f"\n\nPrevious attempt:\n{previous.source}\n\nFeedback:\n{previous.feedback}"
    elif problem.initial and not problem.proof_only:
        text += f"\n\nMethod to repair:\n{problem.initial}"
    return text


def assemble(contract: str, reply: str) -> str:
    fenced = re.fullmatch(r"```(?:dafny|dfy)?\s*(.*?)\s*```", reply.strip(), re.S | re.I)
    body = (fenced[1] if fenced else reply).strip()
    if body.startswith(contract):
        body = body[len(contract):].strip()
    validate_body(body)
    return contract + "\n" + body + "\n"


def check(problem: Problem, source: str, role: str, *, execute: bool, count: int, seed: int) -> Attempt:
    try:
        check_integrity(source)
    except ValueError as exc:
        return Attempt(role, source, "rejected", str(exc))
    with TemporaryDirectory() as directory:
        path = Path(directory) / "candidate.dfy"
        path.write_text(source, encoding="utf-8")
        run = verify_with_method_log(path)
        status = run.outcome.status
        if status in {VerificationStatus.TIMEOUT, VerificationStatus.UNKNOWN, VerificationStatus.TOOL_ERROR}:
            return Attempt(role, source, "tool_error", status.value)
        if status == VerificationStatus.VERIFIED:
            if run.methods is None:
                return Attempt(role, source, "tool_error", "Missing Dafny method log")
            if not run.method_verified(problem.method):
                return Attempt(role, source, "rejected", "No proof of the target method.")
        diagnostics = "\n".join(f"Line {d.line}: {d.message}" for d in run.outcome.diagnostics[:4])
        if status in {VerificationStatus.SYNTAX_ERROR, VerificationStatus.RESOLUTION_ERROR}:
            return Attempt(role, source, "invalid", diagnostics or status.value)
        tested = 0
        if execute:
            result = fuzz(path, problem.name, count, seed)
            tested = result.count
            if result.status != "passed":
                label = "tool_error" if result.status == "error" else result.status
                return Attempt(role, source, label, result.detail, tested)
        if status == VerificationStatus.VERIFIED:
            return Attempt(role, source, "verified+tested" if execute else "verified", tests=tested)
        return Attempt(role, source, "unproved", diagnostics or status.value, tested)


def propose(problem: Problem, ask, previous: Attempt | None = None, **settings) -> Attempt:
    role = "repair" if problem.initial else "translator"
    if problem.proof_only:
        role = "prover"
    elif previous:
        try_proof = previous.status == "unproved" and previous.role != "prover"
        role = "prover" if try_proof else "corrector"
    try:
        reply = ask(prompt(problem, role, previous))
    except ModelError as exc:
        return Attempt(role, "", "provider_error", str(exc))
    try:
        source = assemble(problem.contract, reply)
    except ValueError as exc:
        return Attempt(role, reply[:4000], "rejected", str(exc))
    if role == "prover":
        baseline = problem.initial if problem.proof_only else previous.source
        if executable_fingerprint(source) != executable_fingerprint(baseline):
            return Attempt(role, baseline, "rejected", "The proposed proof changed executable code.")
    return check(problem, source, role, **settings)


def run(problem, ask, limit, *, guided=True, first=None, **settings):
    attempts = [first] if first else []
    while len(attempts) < limit:
        if attempts and (attempts[-1].success or attempts[-1].error):
            break
        previous = attempts[-1] if guided and attempts else None
        attempts.append(propose(problem, ask, previous, **settings))
    return attempts
