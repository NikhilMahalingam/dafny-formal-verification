import platform
import runpy
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_environment.py"
main = runpy.run_path(str(SCRIPT))["main"]


def test_reports_python_and_dafny_versions(capsys):
    version_output = subprocess.CompletedProcess(
        ["dafny", "--version"], 0, stdout="4.11.0\n", stderr=""
    )
    with patch("subprocess.run", return_value=version_output):
        assert main() == 0

    assert capsys.readouterr().out.splitlines() == [
        f"Python: {platform.python_version()}",
        "Dafny: 4.11.0",
    ]


def test_missing_dafny_is_informational(capsys):
    with patch("subprocess.run", side_effect=FileNotFoundError):
        assert main() == 0

    assert "Dafny: not found" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (subprocess.TimeoutExpired("dafny", 10), "timed out"),
        (PermissionError("permission denied"), "permission denied"),
    ],
)
def test_cannot_run_dafny(error, message, capsys):
    with patch("subprocess.run", side_effect=error):
        assert main() == 1

    assert message in capsys.readouterr().out


@pytest.mark.parametrize(
    ("exit_code", "stderr", "message"),
    [
        (2, "could not load runtime", "could not load runtime"),
        (0, "", "returned no version"),
    ],
)
def test_unsuccessful_version_check(exit_code, stderr, message, capsys):
    result = subprocess.CompletedProcess(
        ["dafny", "--version"], exit_code, stdout="", stderr=stderr
    )
    with patch("subprocess.run", return_value=result):
        assert main() == 1

    assert message in capsys.readouterr().out
