"""Interface to the Dafny verifier."""

from .dafny_runner import VerificationResult, verify_file

__all__ = ["VerificationResult", "verify_file"]
