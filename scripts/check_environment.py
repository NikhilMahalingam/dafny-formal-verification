"""Report the Python and Dafny versions available to this project."""

import platform
import subprocess


def main() -> int:
    print(f"Python: {platform.python_version()}")

    try:
        result = subprocess.run(
            ["dafny", "--version"],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
    except FileNotFoundError:
        print("Dafny: not found. Install Dafny and add it to PATH.")
        return 0
    except subprocess.TimeoutExpired:
        print("Dafny: version check timed out.")
        return 1
    except OSError as error:
        print(f"Dafny: could not run the version check ({error}).")
        return 1

    version = result.stdout.strip()
    if result.returncode:
        details = result.stderr.strip() or version
        print(f"Dafny: version check exited with status {result.returncode}.")
        if details:
            print(details)
        return 1
    if not version:
        print("Dafny: version check returned no version.")
        return 1

    print(f"Dafny: {version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
