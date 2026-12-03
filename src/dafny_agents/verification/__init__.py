"""Interface to the Dafny verifier."""

from .dafny_runner import VerificationResult, verify_file
from .diagnostics import (
    Diagnostic,
    VerificationOutcome,
    VerificationStatus,
    classify_result,
    verify_file_structured,
)

__all__ = [
    "Diagnostic",
    "VerificationOutcome",
    "VerificationResult",
    "VerificationStatus",
    "classify_result",
    "verify_file",
    "verify_file_structured",
]
