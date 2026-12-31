from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import create_engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from web.application.power_quote_preview import parse_power_quote
from web.routers import simlab


@pytest.mark.parametrize(("text", "status", "values"), [
    ("Power Play\n$5 to win $12.50\n2.5×", "review", [2.5]),
    ("POWER\n3X\n3x\n2.25 x", "review", [3, 2.25]),
    ("Flex Play\n2x", "flex", []),
    ("Power Play\n$20 to win $50", "unclear", []),
    ("3x", "missing_power", []),
    ("Power Play\n0.5x", "unclear", []),
])
def test_power_preview_requires_visible_power_multiplier(text, status, values):
    assert parse_power_quote(text) == {"status": status, "candidates": values}


def test_queued_simlab_run_persists_inputs_and_reproducible_result(monkeypatch):
    engine = create_engine("sqlite://")
    simlab.SimLabRunModel.__table__.create(engine)
    monkeypatch.setattr(simlab, "SessionLocal", sessionmaker(engine))
    tasks = []

    def submit(kind, run, **kwargs):
        tasks.append(run)
        return {"job_id": "simlab-fixture", "status": "queued"}

    monkeypatch.setattr(simlab.background_jobs, "submit", submit)
    payload = simlab.SimLabRequest(distribution="empirical", parameters=[1, 2, 3], line=2, seed=4)
    assert simlab.start_run(payload)["status"] == "queued"
    with pytest.raises(HTTPException) as exc:
        simlab.get_run("simlab-fixture")
    assert exc.value.status_code == 404
    job = tasks[0](SimpleNamespace(job_id="simlab-fixture", cancelled=False, update=lambda *_: None))
    run = simlab.get_run(job["run_id"])
    assert run["inputs"] == payload.model_dump()
    assert run["result"]["seed"] == 4
    assert run["research_only"]
    assert sum(run["result"]["probabilities"].values()) == pytest.approx(1)
    engine.dispose()


def test_simlab_rejects_invalid_normal_before_queueing():
    with pytest.raises(ValidationError):
        simlab.SimLabRequest(distribution="normal", parameters=[12, 0], line=10, seed=1)


def test_simlab_persistence_failure_returns_plain_language(monkeypatch):
    def fail():
        raise OperationalError("INSERT INTO simlab_runs", {}, RuntimeError("private detail"))

    def submit(kind, run, **kwargs):
        return run(SimpleNamespace(job_id="test", cancelled=False, update=lambda *_: None))

    monkeypatch.setattr(simlab, "SessionLocal", SimpleNamespace(begin=fail))
    monkeypatch.setattr(simlab.background_jobs, "submit", submit)
    payload = simlab.SimLabRequest(distribution="empirical", parameters=[1], line=1, seed=4, iterations=1)
    with pytest.raises(RuntimeError, match=r"^Could not save this simulation\. Check the database setup and try again\.$"):
        simlab.start_run(payload)
