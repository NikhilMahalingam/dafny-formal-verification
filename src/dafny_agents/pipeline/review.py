"""Contract review (06.5): a frozen contract counts as reviewed only when an approval matches its sha256.

Review state comes from two places only: approval records passed in (an approvals file, or the
evaluation harness's reviewed contracts) and an optional reviewer callback (the CLI's TTY prompt).
"""

import json
import re
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from datetime import datetime
from enum import StrEnum
from os import PathLike
from pathlib import Path

from ..safeguards.specification import FrozenSpecification

HOW_INTERACTIVE = "interactive"  # the reviewer callback (part B: the --approve-spec TTY prompt)
HOW_APPROVALS = "approvals"  # a matching entry among PipelineConfig.approvals
_SHA256 = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class ContractApproval:
    """A human approved the frozen contract whose digest is ``sha256``."""

    sha256: str
    reviewer: str
    timestamp: str  # ISO-8601 UTC
    how: str  # e.g. "interactive", "approvals_file", "reviewed_contracts"

    def __post_init__(self) -> None:
        if not isinstance(self.sha256, str) or not _SHA256.fullmatch(self.sha256):
            raise ValueError("sha256 must be 64 lowercase hexadecimal digits")
        for name in ("reviewer", "timestamp", "how"):
            if not isinstance(getattr(self, name), str) or not getattr(self, name).strip():
                raise ValueError(f"{name} must be a non-empty string")

    def to_dict(self) -> dict[str, str]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: object) -> "ContractApproval":
        if not isinstance(data, dict):
            raise ValueError("an approval must be a json object")
        try:
            return cls(data["sha256"], data["reviewer"], data["timestamp"], data["how"])
        except KeyError as exc:
            raise ValueError(f"an approval needs the key {exc.args[0]!r}") from None


@dataclass(frozen=True)
class ReviewDecision:
    """What a reviewer callback answers after reading the frozen contract."""

    approved: bool
    reviewer: str
    comment: str | None = None


type Reviewer = Callable[[FrozenSpecification], ReviewDecision]


class ReviewState(StrEnum):
    APPROVED = "approved"
    DECLINED = "declined"
    UNAVAILABLE = "unavailable"  # no matching approval and no reviewer


@dataclass(frozen=True)
class ReviewOutcome:
    state: ReviewState
    sha256: str
    approval: ContractApproval | None  # set when APPROVED
    reviewer: str | None
    comment: str | None
    timestamp: str
    how: str | None  # "approvals" or "interactive"; None when UNAVAILABLE

    @property
    def reviewed(self) -> bool:
        return self.state is ReviewState.APPROVED

    def to_dict(self) -> dict[str, object]:
        data = asdict(self)
        data["state"] = self.state.value
        return data


def matching_approval(
    frozen: FrozenSpecification, approvals: Iterable[ContractApproval]
) -> ContractApproval | None:
    """The first approval whose ``sha256`` equals ``frozen.sha256``, or None."""
    return next((item for item in approvals if item.sha256 == frozen.sha256), None)


def review_contract(
    frozen: FrozenSpecification,
    approvals: Iterable[ContractApproval],
    reviewer: Reviewer | None,
    *,
    now: Callable[[], datetime],
) -> ReviewOutcome:
    """Look for a matching approval first; otherwise ask ``reviewer`` if there is one."""
    timestamp = now().isoformat()
    approval = matching_approval(frozen, approvals)
    if approval is not None:
        return ReviewOutcome(ReviewState.APPROVED, frozen.sha256, approval, approval.reviewer, None,
                             timestamp, HOW_APPROVALS)
    if reviewer is None:
        return ReviewOutcome(ReviewState.UNAVAILABLE, frozen.sha256, None, None, None, timestamp, None)
    decision = reviewer(frozen)
    if not isinstance(decision, ReviewDecision):
        raise TypeError("the reviewer must return a ReviewDecision")
    comment = decision.comment.strip() if decision.comment and decision.comment.strip() else None
    if not decision.approved:
        return ReviewOutcome(ReviewState.DECLINED, frozen.sha256, None, decision.reviewer, comment,
                             timestamp, HOW_INTERACTIVE)
    approval = ContractApproval(frozen.sha256, decision.reviewer, timestamp, HOW_INTERACTIVE)
    return ReviewOutcome(ReviewState.APPROVED, frozen.sha256, approval, decision.reviewer, comment,
                         timestamp, HOW_INTERACTIVE)


def load_approvals(path: str | PathLike[str]) -> tuple[ContractApproval, ...]:
    """Read approvals from a json list of objects, or from json lines (one object per line)."""
    text = Path(path).read_text(encoding="utf-8")
    stripped = text.strip()
    if not stripped:
        return ()
    if stripped.startswith("["):
        items = json.loads(stripped)
    else:
        items = [json.loads(line) for line in stripped.splitlines() if line.strip()]
    if not isinstance(items, list):
        raise ValueError("an approvals file must hold a json list or json lines")
    return tuple(ContractApproval.from_dict(item) for item in items)
