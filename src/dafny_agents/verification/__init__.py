"""Interface to the Dafny verifier."""

from .dafny_runner import VerificationResult, verify_file
from .diagnostics import (
    Diagnostic,
    VerificationOutcome,
    VerificationStatus,
    classify_result,
    verify_file_structured,
)
from .method_log import MethodLogOutcome, MethodResult, parse_method_log, verify_with_method_log

__all__ = [
    "Diagnostic",
    "MethodLogOutcome",
    "MethodResult",
    "VerificationOutcome",
    "VerificationResult",
    "VerificationStatus",
    "classify_result",
    "parse_method_log",
    "verify_file",
    "verify_file_structured",
    "verify_with_method_log",
]
