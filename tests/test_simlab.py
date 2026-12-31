import pytest

from analytics.simlab import SimulationInput, SimulationStopped, simulate


def test_seeded_empirical_simulation_preserves_pushes_and_replays():
    spec = SimulationInput("empirical", (0, 1, 2), 1, 41)
    first, second = simulate(spec), simulate(spec)
    first.pop("elapsed_seconds")
    second.pop("elapsed_seconds")
    assert first == second
    assert sum(first["probabilities"].values()) == pytest.approx(1)
    assert first["probabilities"]["push"] == pytest.approx(1 / 3, abs=.02)
    assert first["model_uncertainty"] is None


def test_normal_draws_and_batch_cancellation():
    spec = SimulationInput("normal", (12, 2), 12, 42)
    assert simulate(spec)["probabilities"]["over"] == pytest.approx(.5, abs=.02)
    batches = []
    with pytest.raises(SimulationStopped):
        simulate(spec, progress=lambda done, total: batches.append(done), canceled=lambda: bool(batches))
    assert batches == [1000]


def test_rejects_unbounded_runs_and_invalid_distributions():
    with pytest.raises(ValueError):
        simulate(SimulationInput("empirical", (1,), 1, 1, 100_001))
    with pytest.raises(ValueError):
        simulate(SimulationInput("normal", (1, 0), 1, 1))
