"""Load a trusted Dafny Python artifact in a disposable interpreter."""

import json
import sys
import traceback
from importlib import import_module
from pathlib import Path


_SIGNATURES = {
    "Sum": (int,),
    "SquareRoot": (int,),
    "minArray": (list,),
    "maxArray": (list,),
    "BinarySearch": (list, int),
    "Find": (list, int),
    "MaxInteger": (int, int),
    "ArrayMax": (list,),
    "LinearSearch": (list, int),
}


def _adapt_arguments(method: str, arguments: list, array_factory) -> list:
    signature = _SIGNATURES.get(method)
    if signature is None:
        raise ValueError(f"Unsupported benchmark method: {method}")
    if len(arguments) != len(signature):
        raise ValueError(f"{method} expects {len(signature)} arguments")

    converted = []
    for index, (value, expected) in enumerate(zip(arguments, signature), start=1):
        if expected is int:
            if type(value) is not int:
                raise ValueError(f"Argument {index} must be an integer")
            converted.append(value)
        else:
            if type(value) is not list or any(type(item) is not int for item in value):
                raise ValueError(f"Argument {index} must be a list of integers")
            if method == "ArrayMax" and not value:
                raise ValueError("ArrayMax requires a nonempty array")
            array = array_factory(0, len(value))
            for position, item in enumerate(value):
                array[position] = item
            converted.append(array)
    return converted


def _invoke(artifacts: Path, method: str, arguments: list) -> tuple[int, dict]:
    sys.path.insert(0, str(artifacts))
    try:
        try:
            runtime = import_module("_dafny")
            converted = _adapt_arguments(method, arguments, runtime.Array)
            module = import_module("module_")
            target = getattr(module.default__, method, None)
            if not callable(target):
                raise ValueError(f"Method {method} is missing from the compiled program")
        except (AttributeError, ImportError, OSError, SyntaxError, TypeError, ValueError) as exc:
            return 2, {"status": "ADAPTER_ERROR", "error": str(exc)}

        value = target(*converted)
    except Exception as exc:
        traceback.print_exc()
        return 3, {"status": "RUNTIME_ERROR", "error": f"{type(exc).__name__}: {exc}"}

    if type(value) is not int:
        return 2, {"status": "ADAPTER_ERROR", "error": "Expected one integer return value"}
    return 0, {"status": "EXECUTED", "value": value}


def main() -> int:
    artifacts, request, response = map(Path, sys.argv[1:])
    inputs = json.loads(request.read_text(encoding="utf-8"))
    code, outcome = _invoke(artifacts, inputs["method"], inputs["arguments"])
    response.write_text(json.dumps(outcome), encoding="utf-8")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
