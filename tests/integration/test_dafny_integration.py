import shutil
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from dafny_agents.verification import VerificationStatus, verify_file_structured


pytestmark = [
    pytest.mark.dafny_integration,
    pytest.mark.skipif(shutil.which("dafny") is None, reason="Dafny is not on PATH"),
]

_COUNT_TO = """method CountTo(limit: nat) returns (count: nat)
  ensures count == limit
{
  count := 0;
  while count < limit
    invariant count <= limit
    decreases limit - count
  {
    count := count + 1;
  }
}
"""


@pytest.mark.parametrize(
    ("program", "status", "exit_code", "category"),
    [
        pytest.param(_COUNT_TO, VerificationStatus.VERIFIED, 0, None, id="verified"),
        pytest.param(
            "method Wrong() returns (n: int) ensures n == 1 { n := 0; }",
            VerificationStatus.VERIFICATION_FAILED, 4, "postcondition", id="incorrect",
        ),
        pytest.param(
            _COUNT_TO.replace("    invariant count <= limit\n", ""),
            VerificationStatus.VERIFICATION_FAILED, 4, "postcondition", id="incomplete-proof",
        ),
        pytest.param(
            "method Broken( { }", VerificationStatus.SYNTAX_ERROR, 2, "syntax",
            id="invalid-syntax",
        ),
        pytest.param(
            "method WrongType() { var n: int := true; }",
            VerificationStatus.RESOLUTION_ERROR, 2, "resolution", id="type-error",
        ),
    ],
)
def test_verify_standalone_source(tmp_path, program, status, exit_code, category):
    with TemporaryDirectory(dir=tmp_path, prefix="Dafny sources with spaces ") as directory:
        source = Path(directory) / "example program.dfy"
        original = program.encode("utf-8")
        source.write_bytes(original)

        outcome = verify_file_structured(source)

        assert outcome.status is status, outcome.raw
        assert outcome.raw.exit_code == exit_code
        assert outcome.raw.stdout or outcome.raw.stderr
        assert outcome.timeout_origin is None
        if category is not None:
            assert any(item.category == category for item in outcome.diagnostics)
        assert source.read_bytes() == original

    assert not source.exists()
