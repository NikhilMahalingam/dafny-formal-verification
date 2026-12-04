import json
import random
from dataclasses import asdict
from pathlib import Path

import pytest

from dafny_agents.fuzzing import generate_inputs
from dafny_agents.fuzzing._execution_worker import _adapt_arguments


ROOT = Path(__file__).resolve().parents[1]
METHODS = {"max_integer": "MaxInteger", "array_max": "ArrayMax", "linear_search": "LinearSearch"}


def test_supported_ids_match_the_benchmark_manifest():
    manifest = json.loads((ROOT / "evaluation/benchmark_manifest.json").read_text(encoding="utf-8"))
    assert {entry["id"] for entry in manifest["benchmarks"]} == set(METHODS)


@pytest.mark.parametrize("benchmark", METHODS)
def test_seed_and_recorded_configuration_reproduce_a_batch(benchmark):
    batch = generate_inputs(benchmark, seed=7, integer_range=[-5, 20], max_array_length=5)
    replay_config = json.loads(json.dumps(asdict(batch.config)))

    assert generate_inputs(**replay_config) == batch
    assert generate_inputs(**(replay_config | {"seed": 8})).random_cases != batch.random_cases
    assert not generate_inputs(**(replay_config | {"include_edge_cases": False})).edge_cases
    assert generate_inputs(**(replay_config | {"include_edge_cases": False})).random_cases == batch.random_cases


def test_default_generation_uses_a_local_random_generator():
    state = random.getstate()
    batch = generate_inputs("max_integer")

    assert random.getstate() == state
    assert batch.config.seed == 42
    assert batch.config.integer_range == (-100, 100)
    assert batch.config.max_array_length == 50
    assert len(batch.random_cases) == 100
    assert batch.edge_cases


@pytest.mark.parametrize("random_count", [0, 6])
@pytest.mark.parametrize("include_edge_cases", [False, True])
def test_edge_cases_are_additional_to_the_random_count(random_count, include_edge_cases):
    batch = generate_inputs(
        "array_max", random_count=random_count, include_edge_cases=include_edge_cases
    )
    assert len(batch.random_cases) == random_count
    assert bool(batch.edge_cases) is include_edge_cases


@pytest.mark.parametrize("benchmark", METHODS)
@pytest.mark.parametrize(("bounds", "limit"), [((-10, 10), 8), ((4, 4), 1), ((-2, -1), 2)])
def test_all_cases_fit_bounds_and_the_execution_adapter(benchmark, bounds, limit):
    batch = generate_inputs(benchmark, random_count=24, integer_range=bounds, max_array_length=limit)
    for case in batch.edge_cases + batch.random_cases:
        # Use the real adapter with a list standing in for a Dafny runtime array.
        _adapt_arguments(METHODS[benchmark], list(case), lambda initial, n: [initial] * n)
        for argument in case:
            if isinstance(argument, list):
                assert len(argument) <= limit
                if benchmark == "array_max":
                    assert argument
                assert all(bounds[0] <= value <= bounds[1] for value in argument)
            else:
                assert bounds[0] <= argument <= bounds[1]


def test_integer_edges_cover_equal_values_zero_and_large_bounds():
    lower, upper = -(2**80), 2**100
    cases = generate_inputs("max_integer", random_count=0, integer_range=(lower, upper)).edge_cases

    assert (0, 0) in cases
    assert (lower, lower) in cases and (upper, upper) in cases
    assert (lower, upper) in cases and (upper, lower) in cases


def test_array_max_edges_cover_shapes_orders_and_maximum_positions():
    cases = generate_inputs("array_max", random_count=0).edge_cases
    arrays = [values for (values,) in cases]

    assert any(len(values) == 1 for values in arrays)
    assert any(len(set(values)) == 1 < len(values) for values in arrays)
    assert any(1 < len(set(values)) < len(values) for values in arrays)
    assert any(len(values) > 1 and max(values) < 0 for values in arrays)
    assert any(values == sorted(values) and values[0] < values[-1] for values in arrays)
    assert any(values == sorted(values, reverse=True) and values[0] > values[-1] for values in arrays)


def test_search_edges_cover_empty_arrays_hits_misses_and_duplicates():
    cases = generate_inputs("linear_search", random_count=0).edge_cases

    assert any(not values for values, _ in cases)
    assert any(len(values) == 1 and target in values for values, target in cases)
    assert any(values and target not in values for values, target in cases)
    assert any(values.count(target) > 1 for values, target in cases)
    assert any(len(values) > 1 and values[0] == target != values[-1] for values, target in cases)
    assert any(len(values) > 1 and values[-1] == target != values[0] for values, target in cases)
    assert any(target < 0 and target in values for values, target in cases)


@pytest.mark.parametrize("bounds", [(-8, 12), (4, 5), (4, 4)])
def test_randomized_search_deliberately_alternates_hits_and_misses(bounds):
    cases = generate_inputs(
        "linear_search", random_count=40, integer_range=bounds, max_array_length=1,
        include_edge_cases=False,
    ).random_cases

    assert [target in values for values, target in cases] == [True, False] * 20
    if bounds[0] == bounds[1]:
        assert all(values == [] for values, _ in cases[1::2])
    else:
        assert any(values for values, _ in cases[1::2])


def test_zero_array_length_only_generates_empty_searches():
    batch = generate_inputs("linear_search", random_count=5, max_array_length=0)

    assert batch.edge_cases
    assert all(values == [] for values, _ in batch.edge_cases + batch.random_cases)


@pytest.mark.parametrize("benchmark", ["array_max", "linear_search"])
def test_generated_arrays_never_share_mutable_state(benchmark):
    batch = generate_inputs(benchmark, integer_range=(7, 7), max_array_length=1)
    arrays = [case[0] for case in batch.edge_cases + batch.random_cases]
    others_before = [values.copy() for values in arrays[1:]]

    arrays[0].append(20)

    assert arrays[1:] == others_before
    assert len({id(values) for values in arrays}) == len(arrays)


@pytest.mark.parametrize(
    ("benchmark", "options", "error", "message"),
    [
        ("missing", {}, ValueError, "Unsupported benchmark"),
        ("array_max", {"random_count": -1}, ValueError, "random_count"),
        ("array_max", {"random_count": True}, TypeError, "random_count"),
        ("array_max", {"integer_range": (1, -1)}, ValueError, "lower bound"),
        ("array_max", {"integer_range": (1,)}, ValueError, "lower and upper bound"),
        ("array_max", {"integer_range": (0, 1.5)}, TypeError, "upper bound"),
        ("array_max", {"seed": "42"}, TypeError, "seed"),
        ("array_max", {"max_array_length": 0}, ValueError, "positive max_array_length"),
        ("linear_search", {"max_array_length": -1}, ValueError, "max_array_length"),
        ("linear_search", {"max_array_length": 1.5}, TypeError, "max_array_length"),
        ("linear_search", {"include_edge_cases": 1}, TypeError, "include_edge_cases"),
    ],
)
def test_invalid_generation_configurations(benchmark, options, error, message):
    with pytest.raises(error, match=message):
        generate_inputs(benchmark, **options)
