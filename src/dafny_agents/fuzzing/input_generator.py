"""Generate reusable arguments for the three local benchmarks."""

from dataclasses import dataclass
from random import Random

from ..oracles import _require_integer


type Arguments = tuple[int | list[int], ...]


@dataclass(frozen=True)
class InputConfig:
    benchmark_id: str
    random_count: int
    seed: int
    integer_range: tuple[int, int]
    max_array_length: int
    include_edge_cases: bool


@dataclass(frozen=True)
class GeneratedInputs:
    config: InputConfig
    edge_cases: tuple[Arguments, ...]
    random_cases: tuple[Arguments, ...]


def _edge_cases(config: InputConfig) -> tuple[Arguments, ...]:
    lower, upper = config.integer_range
    cases: list[Arguments] = []
    if config.benchmark_id == "max_integer":
        cases.extend([(lower, lower), (upper, upper), (lower, upper), (upper, lower)])
        if lower <= 0 <= upper:
            cases.extend([(0, 0), (lower, 0), (0, upper)])
    elif config.benchmark_id == "array_max":
        middle = (lower + upper) // 2
        arrays = [
            [lower], [upper], [lower, lower], [lower, upper], [upper, lower],
            [lower, lower, upper], [lower, middle, upper], [upper, middle, lower],
        ]
        if lower < 0:
            arrays.append([lower, min(upper, -1)])
        cases.extend((values,) for values in arrays if len(values) <= config.max_array_length)
    else:
        cases.append(([], lower))
        if config.max_array_length >= 1:
            cases.extend([([lower], lower), ([upper], upper)])
            if lower < upper:
                cases.append(([lower], upper))
        if config.max_array_length >= 2:
            cases.extend([([lower, lower], lower), ([lower, upper], lower), ([lower, upper], upper)])

    unique: list[Arguments] = []
    for case in cases:
        if case not in unique:
            unique.append(case)
    return tuple(unique)


def _random_search(config: InputConfig, rng: Random, *, present: bool) -> Arguments:
    lower, upper = config.integer_range
    limit = config.max_array_length
    target = rng.randint(lower, upper)
    if limit == 0 or (not present and lower == upper):
        return [], target

    if present:
        values = [rng.randint(lower, upper) for _ in range(rng.randint(1, limit))]
        values[rng.randrange(len(values))] = target
    else:
        values = []
        for _ in range(rng.randint(0, limit)):
            # Draw from one fewer integer and shift past the excluded target.
            value = rng.randint(lower, upper - 1)
            values.append(value + 1 if value >= target else value)
    return values, target


def _random_case(config: InputConfig, rng: Random, index: int) -> Arguments:
    lower, upper = config.integer_range
    if config.benchmark_id == "max_integer":
        return rng.randint(lower, upper), rng.randint(lower, upper)
    if config.benchmark_id == "array_max":
        length = rng.randint(1, config.max_array_length)
        return ([rng.randint(lower, upper) for _ in range(length)],)
    return _random_search(config, rng, present=index % 2 == 0)


def generate_inputs(
    benchmark_id: str,
    *,
    random_count: int = 100,
    seed: int = 42,
    integer_range: tuple[int, int] | list[int] = (-100, 100),
    max_array_length: int = 50,
    include_edge_cases: bool = True,
) -> GeneratedInputs:
    """Return edge cases and seeded random arguments, with the settings for replay."""
    if benchmark_id not in ("max_integer", "array_max", "linear_search"):
        raise ValueError(f"Unsupported benchmark identifier: {benchmark_id!r}")
    if not isinstance(integer_range, (tuple, list)) or len(integer_range) != 2:
        raise ValueError("integer_range must contain a lower and upper bound")
    lower, upper = integer_range

    for name, value in (
        ("random_count", random_count), ("seed", seed),
        ("lower bound", lower), ("upper bound", upper),
        ("max_array_length", max_array_length),
    ):
        _require_integer(value, name)
    if type(include_edge_cases) is not bool:
        raise TypeError("include_edge_cases must be a boolean")
    if lower > upper:
        raise ValueError("integer_range lower bound must be at most its upper bound")
    if random_count < 0:
        raise ValueError("random_count must be nonnegative")
    if max_array_length < 0:
        raise ValueError("max_array_length must be nonnegative")
    if benchmark_id == "array_max" and max_array_length == 0:
        raise ValueError("array_max requires a positive max_array_length")

    config = InputConfig(
        benchmark_id, random_count, seed, (lower, upper), max_array_length, include_edge_cases
    )
    rng = Random(seed)
    return GeneratedInputs(
        config,
        _edge_cases(config) if include_edge_cases else (),
        tuple(_random_case(config, rng, index) for index in range(random_count)),
    )
