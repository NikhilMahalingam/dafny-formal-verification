import pytest

from dafny_agents.fuzzing._execution_worker import _adapt_arguments


def test_integer_arguments_remain_plain_python_integers():
    values = [2**100, -7]
    assert _adapt_arguments("MaxInteger", values, None) == values


def test_array_arguments_are_copied_into_new_runtime_arrays():
    values = [-5, -2, -2]

    def array_factory(initial, length):
        return [initial] * length

    first = _adapt_arguments("ArrayMax", [values], array_factory)[0]
    first[0] = 100
    second = _adapt_arguments("LinearSearch", [values, -2], array_factory)

    assert second == [[-5, -2, -2], -2]
    assert values == [-5, -2, -2]
    assert _adapt_arguments("LinearSearch", [[], 0], array_factory) == [[], 0]


@pytest.mark.parametrize(
    ("method", "arguments", "message"),
    [
        ("Unknown", [], "Unsupported benchmark method"),
        ("MaxInteger", [1], "expects 2 arguments"),
        ("MaxInteger", [True, 1], "must be an integer"),
        ("MaxInteger", [1.0, 2], "must be an integer"),
        ("ArrayMax", [[1, False]], "must be a list of integers"),
        ("ArrayMax", [3], "must be a list of integers"),
        ("ArrayMax", [[]], "requires a nonempty array"),
        ("LinearSearch", [[1], "1"], "must be an integer"),
    ],
)
def test_invalid_arguments_are_rejected(method, arguments, message):
    with pytest.raises(ValueError, match=message):
        _adapt_arguments(method, arguments, lambda initial, n: [initial] * n)
