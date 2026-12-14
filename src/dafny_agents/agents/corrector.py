"""The Corrector (06.4): diagnoses a failure and repairs the method under a frozen contract.

It is the only agent allowed to change executable code. It makes one model call and
returns a ``CorrectorResponse``; evaluating the proposal belongs to the orchestrator.
"""

from ..llm.types import ChatMessage, LLMProvider
from .base import BaseAgent
from .messages import AgentInput
from .prompting import (
    FUZZ_FAILURES_LIMIT,
    SYSTEM_PREAMBLE,
    render_candidate,
    render_contract,
    render_diagnostics,
    render_fuzz_failures,
    render_history,
    render_json_example,
    render_sections,
)
from .schemas import CorrectorResponse

ROLE = """\
Your role: you repair a Dafny method that fails verification, testing or both.
The contract you are given is authoritative. It was reviewed and frozen, and you must not
change it: keep the signature, every requires, ensures, modifies, reads and decreases clause
and every helper definition exactly as written. You may change the method body: its
executable statements and its proof annotations (loop invariants, loop decreases clauses and
assert statements).
Exception to the program rule above: with the diagnosis contract_suspect you may set
"program" to null instead of returning a program."""

TASK_TEXT = """\
Diagnose why candidate.dfy fails, then return a repaired complete program. The Dafny
diagnostics and any failing test cases below come from the current candidate."""

CONTRACT_AUTHORITY = """\
The contract below is authoritative; do not change it. Your program must satisfy it exactly."""

FUZZ_INTRO = """\
The candidate was compiled and run on these inputs. Each case gives the exact arguments,
the value it returned and the rule a correct result must follow."""

DECISION_PROCEDURE = """\
1. If a concrete input gives a wrong result (see the failing test cases), the code is wrong:
   the diagnosis is implementation_bug. Fix the executable statements, and the proof
   annotations too if they no longer fit.
2. If the code looks right and Dafny only complains about a loop invariant, a termination
   measure, an assertion or a postcondition, the proof may be missing an annotation: the
   diagnosis is missing_proof_annotation. Add or fix loop invariants, decreases clauses or
   assert statements, and leave the executable statements as they are.
3. If you must fix both the code and the proof annotations, the diagnosis is both.
4. Prefer the smallest edit that makes the program correct and verifiable.
5. Only if no implementation can satisfy the contract, or the contract contradicts the
   requirements, the diagnosis is contract_suspect. Explain why in "explanation" and set
   "program" to null. This ends the repair without success, so use it only when you are sure.

The "diagnosis" key takes exactly one of: implementation_bug, missing_proof_annotation, both,
contract_suspect. "explanation" says briefly what was wrong and what you changed. "program" is
the complete repaired program; it is required for every diagnosis except contract_suspect."""


class CorrectorAgent(BaseAgent[CorrectorResponse]):
    """Proposes a diagnosis and a repaired program for one failing candidate.

    ``task`` must carry ``candidate_source`` and ``frozen_contract``; diagnostics, fuzz
    failures, requirements and history are optional. Only the first ``max_fuzz_failures``
    failing cases are shown.
    """

    name = "corrector"
    PROMPT_VERSION = "corrector-1"
    response_model = CorrectorResponse

    def __init__(self, provider: LLMProvider, *, max_output_tokens: int | None = None,
                 max_fuzz_failures: int = FUZZ_FAILURES_LIMIT) -> None:
        super().__init__(provider, max_output_tokens=max_output_tokens)
        if type(max_fuzz_failures) is not int or max_fuzz_failures < 1:
            raise ValueError("max_fuzz_failures must be a positive integer")
        self.max_fuzz_failures = max_fuzz_failures

    def build_messages(self, task: AgentInput) -> list[ChatMessage]:
        if task.candidate_source is None:
            raise ValueError("the Corrector needs task.candidate_source")
        if task.frozen_contract is None:
            raise ValueError("the Corrector needs task.frozen_contract")
        fuzz = None
        if task.fuzz_failures:
            fuzz = f"{FUZZ_INTRO}\n" + render_fuzz_failures(
                task.fuzz_failures, limit=self.max_fuzz_failures)
        history = render_history(task.history) if task.history else None
        user = "\n\n".join([
            render_sections([("Task", TASK_TEXT)]).rstrip(),
            f"{CONTRACT_AUTHORITY}\n{render_contract(task.frozen_contract)}",
            render_sections([
                ("Requirements", task.requirements),
                ("Candidate", render_candidate(task.candidate_source)),
                ("Dafny diagnostics", render_diagnostics(task.diagnostics)),
                ("Failing test cases", fuzz),
                ("How to decide", DECISION_PROCEDURE),
                ("Reply format", render_json_example(CorrectorResponse.EXAMPLE)),
                ("Earlier attempts", history),
            ]).rstrip(),
        ]) + "\n"
        return [ChatMessage("system", f"{SYSTEM_PREAMBLE}\n\n{ROLE}"), ChatMessage("user", user)]
