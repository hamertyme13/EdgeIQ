"""Bounded, reproducible, caller-supplied SimLab experiments."""

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from math import exp, isfinite, sqrt
from random import Random
from statistics import fmean, pstdev
from time import monotonic

ENGINE_VERSION = "simlab-v2"
MODES = {"quick": 1_000, "standard": 10_000, "deep": 50_000, "research": 100_000}


class SimulationStopped(RuntimeError):
    pass


@dataclass(frozen=True)
class SimulationInput:
    distribution: str
    parameters: tuple[float, ...]
    line: float
    seed: int
    iterations: int = 10_000


def _sampler(spec: SimulationInput, rng: Random) -> Callable[[], float]:
    values = spec.parameters
    if not values or len(values) > 10_000 or not all(isfinite(x) and abs(x) <= 1e9 for x in values):
        raise ValueError("Distribution parameters are missing or outside supported bounds.")
    if spec.distribution == "empirical":
        return lambda: rng.choice(values)
    if spec.distribution == "normal" and len(values) == 2 and values[1] > 0:
        return lambda: rng.gauss(*values)
    if spec.distribution == "poisson" and len(values) == 1 and 0 <= values[0] <= 100:
        threshold = exp(-values[0])

        def poisson() -> int:
            product = rng.random()
            count = 0
            while product > threshold:
                count += 1
                product *= rng.random()
            return count

        return poisson
    raise ValueError("Invalid parameters for the selected distribution.")


def simulate(
    spec: SimulationInput, *, canceled: Callable[[], bool] = lambda: False,
    progress: Callable[[int, int], None] = lambda *_: None, timeout_seconds: float = 10,
) -> dict:
    if (type(spec.iterations) is not int or not 1 <= spec.iterations <= 100_000
            or type(spec.seed) is not int or not 0 <= spec.seed < 2**64
            or not isfinite(spec.line) or not isfinite(timeout_seconds) or not 0 < timeout_seconds <= 60):
        raise ValueError("Invalid simulation size, seed, line, or timeout.")
    start = monotonic()
    draw = _sampler(spec, Random(spec.seed))
    samples = []
    counts = Counter()
    for offset in range(0, spec.iterations, 1000):
        if canceled() or monotonic() - start >= timeout_seconds:
            raise SimulationStopped("Simulation canceled or timed out.")
        for _ in range(min(1000, spec.iterations - offset)):
            value = draw()
            counts["over" if value > spec.line else "under" if value < spec.line else "push"] += 1
            samples.append(value)
        progress(len(samples), spec.iterations)
    if canceled() or monotonic() - start >= timeout_seconds:
        raise SimulationStopped("Simulation canceled or timed out.")
    samples.sort()
    n = len(samples)

    def quantile(p):
        index = p * (n - 1)
        low = int(index)
        return samples[low] + (index - low) * (samples[min(low + 1, n - 1)] - samples[low])

    probabilities = {key: counts[key] / n for key in ("over", "under", "push")}
    return {
        "simulation_id": sha256(repr((ENGINE_VERSION, spec)).encode()).hexdigest(),
        "engine_version": ENGINE_VERSION, "seed": spec.seed, "iterations": n, "line": spec.line,
        "mean": fmean(samples), "median": quantile(.5), "standard_deviation": pstdev(samples),
        "minimum": samples[0], "maximum": samples[-1],
        "quantiles": {str(p): quantile(p) for p in (.05, .1, .25, .75, .9, .95)},
        "probabilities": probabilities,
        "sampling_standard_error": {key: sqrt(p * (1 - p) / n) for key, p in probabilities.items()},
        "model_uncertainty": None, "elapsed_seconds": monotonic() - start, "research_only": True,
    }
