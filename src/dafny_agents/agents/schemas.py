"""Structured agent replies, validated at the model boundary with Pydantic v2."""

import json
import re
from enum import StrEnum
from typing import ClassVar

from pydantic import BaseModel, ConfigDict, field_validator, model_validator

PROGRAM_MAX_BYTES = 32 * 1024

_PROGRAM_FENCE = re.compile(r"\A```[A-Za-z0-9_+-]*[ \t]*\r?\n(.*?)\r?\n?```\Z", re.DOTALL)

_EXAMPLE_PROGRAM = """\
method SumUpTo(n: nat) returns (total: nat)
  ensures total == n * (n + 1) / 2
{
  total := 0;
  var i := 0;
  while i < n
    invariant 0 <= i <= n
    invariant total == i * (i + 1) / 2
    decreases n - i
  {
    i := i + 1;
    total := total + i;
  }
}
"""


def clean_program(program: str) -> str:
    """Strip one Markdown fence around a program; reject blank or oversized programs."""
    stripped = program.strip()
    match = _PROGRAM_FENCE.match(stripped)
    if match:
        stripped = match[1].strip()
    if not stripped:
        raise ValueError("program is empty")
    size = len(stripped.encode())
    if size > PROGRAM_MAX_BYTES:
        raise ValueError(f"program is {size} bytes; the limit is {PROGRAM_MAX_BYTES} bytes")
    return stripped + "\n"


class _Reply(BaseModel):
    model_config = ConfigDict(extra="forbid")

    EXAMPLE: ClassVar[str]  # hand-written JSON shown to the model

    @field_validator("program", check_fields=False)
    @classmethod
    def _clean_program(cls, value: str | None) -> str | None:
        return None if value is None else clean_program(value)


class TranslatorResponse(_Reply):
    program: str  # complete Dafny source
    assumptions: list[str]  # ambiguities in the requirements and how they were resolved

    EXAMPLE: ClassVar[str] = json.dumps({
        "program": _EXAMPLE_PROGRAM,
        "assumptions": ["n is a natural number, so the sum of an empty range is 0."],
    }, indent=2)


class ProverResponse(_Reply):
    program: str  # complete source; executable statements unchanged
    notes: str  # which invariants were added and why (short)

    EXAMPLE: ClassVar[str] = json.dumps({
        "program": _EXAMPLE_PROGRAM,
        "notes": "Added the bounds invariant on i and the closed form of total; "
                 "n - i decreases on every iteration.",
    }, indent=2)


class Diagnosis(StrEnum):
    IMPLEMENTATION_BUG = "implementation_bug"
    MISSING_PROOF_ANNOTATION = "missing_proof_annotation"
    BOTH = "both"
    CONTRACT_SUSPECT = "contract_suspect"  # cannot be fixed under the frozen contract


class CorrectorResponse(_Reply):
    diagnosis: Diagnosis
    explanation: str
    program: str | None = None  # None only when diagnosis == CONTRACT_SUSPECT

    @model_validator(mode="after")
    def _program_required(self) -> "CorrectorResponse":
        if self.program is None and self.diagnosis is not Diagnosis.CONTRACT_SUSPECT:
            raise ValueError("program is required unless diagnosis is contract_suspect")
        return self

    EXAMPLE: ClassVar[str] = json.dumps({
        "diagnosis": "implementation_bug",
        "explanation": "The loop added i before incrementing it, so it summed 0..n-1 "
                       "instead of 1..n.",
        "program": _EXAMPLE_PROGRAM,
    }, indent=2)
