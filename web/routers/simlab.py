"""Research-only simulations behind the application's existing access policy."""

import logging
from datetime import UTC, datetime
from hashlib import sha256
from typing import Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, FiniteFloat, model_validator
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool

from analytics.simlab import ENGINE_VERSION, SimulationInput, SimulationStopped, simulate
from repository.database import SessionLocal
from repository.models.simlab_run_model import SimLabRunModel
from services.background_jobs import JobCancelled, JobContext, background_jobs
from web.application.power_quote_preview import MAX_IMAGE_BYTES, parse_power_quote, read_image_text

router = APIRouter(prefix="/api/simlab", tags=["simlab"])
_log = logging.getLogger(__name__)


class SimLabRequest(BaseModel):
    distribution: Literal["empirical", "normal", "poisson"]
    parameters: list[FiniteFloat] = Field(min_length=1, max_length=10_000)
    line: FiniteFloat
    seed: int = Field(ge=0, lt=2**64)
    iterations: int = Field(default=10_000, ge=1, le=100_000)

    @model_validator(mode="after")
    def validate_parameters(self):
        if any(abs(x) > 1e9 for x in self.parameters):
            raise ValueError("Distribution parameters exceed supported bounds.")
        if self.distribution == "normal" and (len(self.parameters) != 2 or self.parameters[1] <= 0):
            raise ValueError("Normal simulations require a mean and positive standard deviation.")
        if self.distribution == "poisson" and (len(self.parameters) != 1 or not 0 <= self.parameters[0] <= 100):
            raise ValueError("Poisson simulations require one rate between 0 and 100.")
        return self


@router.post("/power-quote-preview")
async def preview_power_quote(request: Request) -> dict:
    if not request.client or request.client.host not in {"127.0.0.1", "::1"} or request.url.hostname not in {
        "localhost", "127.0.0.1", "::1"
    }:
        raise HTTPException(403, "Screenshot reading is available only on the local desktop.")
    if request.headers.get("content-type") not in {"image/png", "image/jpeg", "image/webp"}:
        raise HTTPException(415, "Use a PNG, JPEG or WebP screenshot.")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > MAX_IMAGE_BYTES:
            raise HTTPException(413, "Choose a screenshot under 8 MB.")
        raw.extend(chunk)
    text = await run_in_threadpool(read_image_text, bytes(raw))
    return parse_power_quote(text) if text else {"status": "unreadable", "candidates": []}


@router.post("/runs", status_code=202)
def start_run(payload: SimLabRequest) -> dict:
    spec = SimulationInput(
        payload.distribution, tuple(payload.parameters), payload.line, payload.seed, payload.iterations,
    )
    inputs = payload.model_dump()
    key = sha256(payload.model_dump_json().encode()).hexdigest()

    def run(context: JobContext) -> dict:
        try:
            result = simulate(
                spec, canceled=lambda: context.cancelled,
                progress=lambda done, total: context.update(1 + int(94 * done / total), "Sampling outcomes."),
            )
        except SimulationStopped as exc:
            if context.cancelled:
                raise JobCancelled("Simulation canceled.") from exc
            raise
        context.update(97, "Saving research result.")
        try:
            with SessionLocal.begin() as session:
                session.add(SimLabRunModel(
                    run_id=context.job_id, created_at=datetime.now(UTC).isoformat(),
                    engine_version=ENGINE_VERSION, inputs=inputs, result=result,
                ))
        except SQLAlchemyError as exc:
            _log.exception("Could not persist SimLab run %s", context.job_id)
            raise RuntimeError("Could not save this simulation. Check the database setup and try again.") from exc
        return {"run_id": context.job_id, "research_only": True, "message": "Simulation saved."}

    return background_jobs.submit("simlab", run, dedupe_key=f"simlab:{ENGINE_VERSION}:{key}", label="SimLab research run")


@router.get("/runs/{run_id}")
def get_run(run_id: str) -> dict:
    with SessionLocal() as session:
        row = session.get(SimLabRunModel, run_id)
        if row is None:
            raise HTTPException(status_code=404, detail="No completed simulation found.")
        return {"run_id": row.run_id, "created_at": row.created_at, "engine_version": row.engine_version,
                "inputs": row.inputs, "result": row.result, "research_only": True}
