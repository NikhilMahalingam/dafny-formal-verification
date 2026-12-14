"""Generate one method at a time under a fixed benchmark contract."""

import re
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from .fuzzing.fuzzer import BENCHMARKS, fuzz
from .llm import ModelError
from .safeguards import check_integrity, executable_fingerprint, validate_body
from .verification import VerificationStatus, verify_with_method_log


@dataclass(frozen=True)
class Problem:
    name: str
    requirements: str
    contract: str
    initial: str = ""

    @classmethod
    def load(cls, name: str, variant: str = "translate"):
        folder = Path("benchmarks") / name
        contract = (folder / "signature.dfy").read_text(encoding="utf-8").strip()
        requirements = (folder / "requirements.md").read_text(encoding="utf-8").strip()
        source = "" if variant == "translate" else (folder / f"{variant}.dfy").read_text(encoding="utf-8")
        if source and not source.startswith(contract + "\n{"):
            raise ValueError("Repair input does not match the benchmark contract")
        return cls(name, requirements, contract, source)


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
    if previous:
        text += f"\n\nPrevious attempt:\n{previous.source}\n\nFeedback:\n{previous.feedback}"
    elif problem.initial:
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
    integrity = check_integrity(source)
    if not integrity.ok:
        return Attempt(role, source, "rejected", "; ".join(integrity.violations[:3]))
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
            if not run.method_verified(BENCHMARKS[problem.name][0]):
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
    if previous:
        role = "prover" if previous.status == "unproved" and previous.role != "prover" else "corrector"
    try:
        reply = ask(prompt(problem, role, previous))
    except ModelError as exc:
        return Attempt(role, "", "provider_error", str(exc))
    try:
        source = assemble(problem.contract, reply)
    except ValueError as exc:
        return Attempt(role, reply[:4000], "rejected", str(exc))
    if role == "prover" and executable_fingerprint(source) != executable_fingerprint(previous.source):
        return Attempt(role, previous.source, "rejected", "The proposed proof changed executable code.")
    return check(problem, source, role, **settings)


def run(problem, ask, limit, *, guided=True, first=None, **settings):
    attempts = [first] if first else []
    while len(attempts) < limit:
        if attempts and (attempts[-1].success or attempts[-1].error):
            break
        previous = attempts[-1] if guided and attempts else None
        attempts.append(propose(problem, ask, previous, **settings))
    return attempts
