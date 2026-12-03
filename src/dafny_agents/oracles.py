"""Check benchmark results independently of the Dafny implementations.

Invalid inputs raise TypeError or ValueError. With valid inputs, a wrong
result, including a non-integer result, returns False.
"""

from collections.abc import Sequence


def _require_integer(value: object, name: str) -> None:
    if type(value) is not int:
        raise TypeError(f"{name} must be an integer")


def _require_integer_sequence(values: Sequence[int]) -> None:
    if not isinstance(values, Sequence) or isinstance(values, (str, bytes, bytearray)):
        raise TypeError("values must be an integer sequence")
    if any(type(value) is not int for value in values):
        raise TypeError("values must contain only integers")


def check_max_integer(first: int, second: int, result: object) -> bool:
    """Check that the result is the greater of two integers."""
    _require_integer(first, "first")
    _require_integer(second, "second")
    return type(result) is int and result == max(first, second)


def check_array_max(values: Sequence[int], result: object) -> bool:
    """Check that the result is the maximum of a nonempty integer sequence."""
    _require_integer_sequence(values)
    if len(values) == 0:
        raise ValueError("values must not be empty")
    return type(result) is int and result == max(values)


def check_linear_search(values: Sequence[int], target: int, result: object) -> bool:
    """Accept any matching index, or -1 when the target is absent."""
    _require_integer_sequence(values)
    _require_integer(target, "target")
    if type(result) is not int:
        return False
    if result == -1:
        return target not in values
    return 0 <= result < len(values) and values[result] == target
