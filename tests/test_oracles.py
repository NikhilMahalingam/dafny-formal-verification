import pytest

from dafny_agents.oracles import (
    check_array_max,
    check_linear_search,
    check_max_integer,
)


@pytest.mark.parametrize(
    ("first", "second", "result", "correct"),
    [
        (5, 3, 5, True),
        (5, 3, 3, False),
        (-9, -2, -2, True),
        (4, 4, 4, True),
        (1, 0, True, False),
    ],
)
def test_check_max_integer(first, second, result, correct):
    assert check_max_integer(first, second, result) is correct


@pytest.mark.parametrize(("first", "second"), [(True, 1), (1, 2.5)])
def test_max_integer_rejects_noninteger_inputs(first, second):
    with pytest.raises(TypeError):
        check_max_integer(first, second, None)


@pytest.mark.parametrize(
    ("values", "result", "correct"),
    [
        ((7,), 7, True),
        ([-9, -2, -5], -2, True),
        ([4, 4, 1, 4], 4, True),
        ([1, 3, 10], 10, True),
        ([1, 3, 10], 3, False),
        ([4], 5, False),
        ([4], 4.0, False),
    ],
)
def test_check_array_max(values, result, correct):
    assert check_array_max(values, result) is correct


def test_array_max_rejects_empty_input():
    with pytest.raises(ValueError):
        check_array_max([], None)


@pytest.mark.parametrize("values", [None, "12", b"12", [1, False]])
def test_array_max_rejects_invalid_input_types(values):
    with pytest.raises(TypeError):
        check_array_max(values, None)


@pytest.mark.parametrize(
    ("values", "target", "result", "correct"),
    [
        ([], 6, -1, True),
        ([], 6, 0, False),
        ([7], 7, 0, True),
        ([7], 0, -1, True),
        ([-9, -2, -5], -2, 1, True),
        ([4, 4, 1, 4], 4, 0, True),
        ([4, 4, 1, 4], 4, 3, True),
        ([4, 4, 1, 4], 4, 2, False),
        ([2, 4, 6], 6, 2, True),
        ([2, 4, 6], 6, -1, False),
        ([2, 4, 6], 5, -1, True),
        ([2, 4, 6], 6, 3, False),
        ([2, 4, 6], 4, -2, False),
        ([2, 4, 6], 4, True, False),
    ],
)
def test_check_linear_search(values, target, result, correct):
    assert check_linear_search(values, target, result) is correct


@pytest.mark.parametrize(("values", "target"), [([1, 2.5], 1), ([], False)])
def test_linear_search_rejects_invalid_input_types(values, target):
    with pytest.raises(TypeError):
        check_linear_search(values, target, None)
