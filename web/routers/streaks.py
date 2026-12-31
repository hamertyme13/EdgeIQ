from datetime import UTC, date, datetime
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field, FiniteFloat

from repository.models.streak_model import StreakModel
from web.application.streak_service import (
    StreakError,
    append_picks,
    import_tracked_openers,
    list_streaks,
    new_streak,
    paper_streak_provider,
    record_cash_out,
    record_result,
    streak_payload,
    write_streaks,
)

router = APIRouter(prefix="/api/streaks", tags=["streaks"])


class StreakPick(BaseModel):
    platform: Literal["Underdog"]
    player: str = Field(min_length=1, max_length=150, pattern=r"\S")
    sport: str = Field(min_length=1, max_length=30, pattern=r"\S")
    stat: str = Field(min_length=1, max_length=100, pattern=r"\S")
    direction: Literal["Over", "Under"]
    line: FiniteFloat = Field(ge=0, le=1e6)
    game: str = Field(default="", max_length=200)
    game_time: str = Field(default="", max_length=50)


class StreakPicks(BaseModel):
    props: list[StreakPick] = Field(min_length=1, max_length=2)


class StreakStart(StreakPicks):
    mode: Literal["paper", "tracked"]
    wager: FiniteFloat | None = Field(default=None, gt=0, le=1e6)


class StreakImport(BaseModel):
    opening_day: date
    confirmed_opening_wins: Literal[True]
    wager: FiniteFloat = Field(gt=0, le=1e6)
    props: list[StreakPick] = Field(min_length=2, max_length=3)


class StreakResult(BaseModel):
    index: int = Field(ge=0)
    result: Literal["Win", "Loss", "Push"]


class StreakCashOut(BaseModel):
    amount: FiniteFloat = Field(gt=0, le=1e9)


@router.get("")
def get_streaks():
    return {"streaks": list_streaks(datetime.now(UTC)), "automatic_paper_provider": paper_streak_provider()}


@router.post("", status_code=201)
def create_streak(payload: StreakStart):
    if payload.mode == "tracked" and payload.wager is None:
        raise HTTPException(422, "Enter the stake shown in Underdog.")
    now = datetime.now(UTC)
    try:
        with write_streaks() as session:
            row = new_streak(session, payload.mode, [prop.model_dump() for prop in payload.props], now,
                             wager=payload.wager if payload.mode == "tracked" else None)
            return streak_payload(row, now)
    except StreakError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/import")
def import_streak(payload: StreakImport):
    now = datetime.now(UTC)
    try:
        with write_streaks() as session:
            row = import_tracked_openers(session, payload.opening_day,
                [prop.model_dump() for prop in payload.props], payload.wager, now)
            return streak_payload(row, now)
    except StreakError as exc:
        raise HTTPException(409, str(exc)) from exc


def _mutate(streak_id, operation):
    now = datetime.now(UTC)
    try:
        with write_streaks() as session:
            row = session.get(StreakModel, streak_id)
            if row is None:
                raise HTTPException(404, "Streak not found.")
            if row.slot is not None:
                raise HTTPException(409, "Automatic paper streaks use verified results and cannot be edited.")
            operation(row, now)
            return streak_payload(row, now)
    except StreakError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/{streak_id}/advance")
def advance_streak(streak_id: str, payload: StreakPicks):
    return _mutate(streak_id, lambda row, now: append_picks(row, [p.model_dump() for p in payload.props], now))


@router.post("/{streak_id}/result")
def grade_streak(streak_id: str, payload: StreakResult):
    return _mutate(streak_id, lambda row, now: record_result(
        row, payload.index, payload.result, source="user reported", now=now,
    ))


@router.post("/{streak_id}/cash-out")
def cash_out_streak(streak_id: str, payload: StreakCashOut):
    return _mutate(streak_id, lambda row, now: record_cash_out(row, payload.amount, now))
