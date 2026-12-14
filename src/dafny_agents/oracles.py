#Check benchmark results independently of the Dafny implementations.
from collections.abc import Mapping, Sequence
from types import MappingProxyType


#Send only the rule text to the agent so prompts contain no benchmark IDs.
ORACLE_RULES: Mapping[str, str] = MappingProxyType({
    "max_integer": "the larger of first and second (their shared value when they are equal)",
    "array_max": "the largest element of values",
    "linear_search": "any index i with values[i] == target, or -1 if target does not occur in values",
})


def _require_integer(value: object, name: str) -> None:
    #bool is a subclass of int in Python, but not a Dafny integer
    if type(value) is not int:
        raise TypeError(f"{name} must be an integer")


def _require_integer_sequence(values: Sequence[int]) -> None:
    if not isinstance(values, Sequence) or isinstance(values, (str, bytes, bytearray)):
        raise TypeError("values must be an integer sequence")
    if any(type(value) is not int for value in values):
        raise TypeError("values must contain only integers")


def _expected_max_integer(first: int, second: int) -> int:
    _require_integer(first, "first")
    _require_integer(second, "second")
    return max(first, second)


def _expected_array_max(values: Sequence[int]) -> int:
    _require_integer_sequence(values)
    if len(values) == 0:
        raise ValueError("values must not be empty")
    return max(values)


def _validate_search_inputs(values: Sequence[int], target: int) -> None:
    _require_integer_sequence(values)
    _require_integer(target, "target")


def check_max_integer(first: int, second: int, result: object) -> bool:
    """Check that the result is the greater of two integers."""
    expected = _expected_max_integer(first, second)
    return type(result) is int and result == expected


def check_array_max(values: Sequence[int], result: object) -> bool:
    """Check that the result is the maximum of a nonempty integer sequence."""
    expected = _expected_array_max(values)
    return type(result) is int and result == expected


def check_linear_search(values: Sequence[int], target: int, result: object) -> bool:
    """Accept any matching index, or -1 when the target is absent."""
    _validate_search_inputs(values, target)
    if type(result) is not int:
        return False
    if result == -1:
        return target not in values
    return 0 <= result < len(values) and values[result] == target
