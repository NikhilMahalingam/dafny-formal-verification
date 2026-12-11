"""The Prover agent (06.3): proof annotations for code that is believed correct.

The Prover may only add, remove or edit loop ``invariant`` and loop ``decreases`` clauses and
add plain ``assert e;`` statements, the edits that ``executable_fingerprint`` erases. The
orchestrator checks every proposal with ``evaluate_candidate(..., preserve_executable_of=...)``.
"""

from collections.abc import Iterable, Sequence

from ..llm.types import ChatMessage, LLMProvider
from .base import BaseAgent
from .messages import AgentInput, DiagnosticView
from .prompting import (
    PROMPTING_VERSION,
    SYSTEM_PREAMBLE,
    render_candidate,
    render_contract,
    render_diagnostics,
    render_history,
    render_json_example,
    render_sections,
)
from .schemas import ProverResponse

PROVER_ROLE = """\
You are the Prover. The program in candidate.dfy is believed to be correct, but Dafny cannot
verify it yet. Make it verify by changing proof annotations only."""

PROVER_RULES = """\
You may only:
- add, remove or edit loop invariant clauses
- add, remove or edit decreases clauses on loops
- add assert statements of the form `assert e;`
You may not:
- change the method signature or its requires, ensures, modifies, reads or decreases clauses
- add, remove, reorder or change any executable statement, loop guard, condition or expression
- use `assert e by { ... }`, ghost variables, lemmas, or new functions or predicates
If you think the code itself is wrong, still return the program with your best annotations
and say so in notes."""

PROVER_GUIDANCE = """\
- Every invariant must hold before the loop starts and be preserved by each iteration.
- Bound every loop index, for example `invariant 0 <= i <= a.Length`.
- State what the part already scanned satisfies, as an invariant of the form
  `forall k :: 0 <= k < i ==> (a property of a[k])`.
- When the loop ends, the invariants together with the negated loop guard must imply what
  the code after the loop needs, usually the postcondition.
- A decreases expression must be non-negative and strictly decrease on every iteration,
  for example `decreases a.Length - i`."""

EXAMPLE_BEFORE = """\
method SumOfOdds(n: nat) returns (total: nat)
  ensures total == n * n
{
  total := 0;
  var i := 0;
  while i < n
  {
    total := total + 2 * i + 1;
    i := i + 1;
  }
}
"""

EXAMPLE_AFTER = """\
method SumOfOdds(n: nat) returns (total: nat)
  ensures total == n * n
{
  total := 0;
  var i := 0;
  while i < n
    invariant 0 <= i <= n
    invariant total == i * i
    decreases n - i
  {
    total := total + 2 * i + 1;
    i := i + 1;
  }
}
"""

EXAMPLE_TEXT = f"""\
Before (Dafny cannot prove the postcondition):
```dafny
{EXAMPLE_BEFORE.rstrip()}
```
After (only loop annotations were added; every other line is unchanged):
```dafny
{EXAMPLE_AFTER.rstrip()}
```"""

DIAGNOSTIC_HINTS: dict[str, str] = {
    "postcondition": (
        "The invariants and the negated loop guard do not imply the postcondition: add an "
        "invariant that states what the part already scanned satisfies."),
    "invariant_initialization": (
        "An invariant does not hold before the loop starts: weaken it or correct its bounds."),
    "invariant_maintenance": (
        "An invariant is too strong, or another invariant that it depends on is missing."),
    "bounds": "Bound the array index with an invariant such as `0 <= i <= a.Length`.",
    "termination": (
        "Give the loop a decreases expression that is non-negative and strictly decreases, "
        "such as `a.Length - i`."),
    "assertion": (
        "An assert does not follow from what is known at that point: strengthen the loop "
        "invariants or remove the assert."),
}

HINTS_VERSION_TAG = "hints"


def suggest_from_diagnostics(diagnostics: Iterable[DiagnosticView]) -> tuple[str, ...]:
    """One hint per known diagnostic category, in order of first occurrence.

    Uses only the sanitized ``category`` of each view, never its message text; unknown
    categories give no hint.
    """
    hints: list[str] = []
    for item in diagnostics:
        hint = DIAGNOSTIC_HINTS.get(item.category)
        if hint is not None and hint not in hints:
            hints.append(hint)
    return tuple(hints)


class ProverAgent(BaseAgent[ProverResponse]):
    """Asks for loop invariants, loop decreases clauses and asserts under a frozen contract.

    ``diagnostic_hints`` (off by default) adds the ``suggest_from_diagnostics`` hints to the
    prompt and marks the prompt version, so 06.5 can compare runs with and without them.
    """

    name = "prover"
    PROMPT_VERSION = "prover-1"
    response_model = ProverResponse

    def __init__(self, provider: LLMProvider, *, max_output_tokens: int | None = None,
                 diagnostic_hints: bool = False) -> None:
        super().__init__(provider, max_output_tokens=max_output_tokens)
        self.diagnostic_hints = diagnostic_hints

    @property
    def prompt_version(self) -> str:
        version = self.PROMPT_VERSION
        if self.diagnostic_hints:
            version += f"-{HINTS_VERSION_TAG}"
        return f"{version}+{PROMPTING_VERSION}"

    def system_prompt(self) -> str:
        """The fixed part of the prompt: the same for every task."""
        return SYSTEM_PREAMBLE + "\n\n" + render_sections([
            ("Your task", PROVER_ROLE),
            ("Rules", PROVER_RULES),
            ("How to write the proof", PROVER_GUIDANCE),
            ("Example", EXAMPLE_TEXT),
            ("Reply format", render_json_example(ProverResponse.EXAMPLE)),
        ]).rstrip()

    def build_messages(self, task: AgentInput) -> Sequence[ChatMessage]:
        """System message with the fixed rules; user message with this task's sections.

        Requirements, signature and fuzz failures are not shown: the Prover works from the
        frozen contract and Dafny's diagnostics. Raises ``ValueError`` when the candidate
        source or the frozen contract is missing.
        """
        if task.candidate_source is None:
            raise ValueError("the Prover needs a candidate source")
        if task.frozen_contract is None:
            raise ValueError("the Prover needs a frozen contract")
        contract_title, _, contract_body = render_contract(task.frozen_contract).partition("\n")
        sections: list[tuple[str, str | None]] = [
            (contract_title, contract_body),
            ("Program to prove", render_candidate(task.candidate_source)),
            ("Dafny diagnostics", render_diagnostics(task.diagnostics)),
        ]
        if self.diagnostic_hints:
            hints = suggest_from_diagnostics(task.diagnostics)
            sections.append(("Hints", "\n".join(f"- {hint}" for hint in hints) or None))
        sections.append(("Earlier attempts", render_history(task.history)))
        user = render_sections(sections).rstrip() + (
            "\n\nReturn the complete program with proof annotations added, as one json object.")
        return [ChatMessage("system", self.system_prompt()), ChatMessage("user", user)]
