"""Prospective workload-market evidence, isolated from recommendation release."""

from collections import defaultdict
from datetime import UTC, datetime
from math import isfinite
from time import monotonic

from analytics.probabilistic_forecast import forecast_prop
from repository.repositories.board_offer_repository import BoardOfferRepository
from repository.repositories.model_rehabilitation_repository import ModelRehabilitationRepository
from utils.time import utc_now

SHADOW_PREFIX = "workload-stat-board/"
MARKETS = {
    "NFL": "Passing Yards",
    "NCAAF": "Rushing Yards",
    "MLB": "Pitcher Strikeouts",
    "NHL": "Shots on Goal",
}


def collect_stat_shadow(sport: str, *, apply: bool = False, limit: int = 30) -> dict:
    stat = MARKETS[sport]
    budget = max(1, min(limit, 100))
    board = BoardOfferRepository.stat_shadow_candidates(sport, stat, limit=max(500, budget * 10))
    grouped = defaultdict(list)
    skipped = 0
    deadline = monotonic() + 45
    attempted = 0
    for offer in board["candidates"][:budget]:
        if monotonic() >= deadline:
            break
        attempted += 1
        forecast = forecast_prop(offer["player"], sport, stat, offer["line"], "Over",
                                 game_time=offer["game_time"], game=offer["game"], team=offer["team"])
        if (forecast.source != "verified_history_distribution" or forecast.probability is None
                or not isfinite(forecast.probability) or not 0 < forecast.probability <= 100
                or _start_utc(offer["game_time"]) <= datetime.now(UTC)):
            skipped += 1
            continue
        grouped[f"{SHADOW_PREFIX}{sport.lower()}/{forecast.model_version}"].append({
            **offer, "probability": forecast.probability, "projection": forecast.projection,
            "forecast_snapshot": forecast.snapshot(), "cohort_origin": "trackable_standard_board",
        })
    writes = [
        ModelRehabilitationRepository.queue_shadow(rows, model_version=version, cohort_date=board["day"], target=None)
        for version, rows in grouped.items()
    ] if apply else []
    return {
        "sport": sport, "stat": stat, "day": board["day"], "preview": not apply,
        "candidates": len(board["candidates"]), "attempted": attempted, "skipped_unverified": skipped,
        "qualified": sum(map(len, grouped.values())), "created": sum(row["created"] for row in writes),
        "scan_limit_reached": board["scan_limit_reached"], "checked_at": utc_now().isoformat(),
    }


def _start_utc(value: str) -> datetime:
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return stamp.replace(tzinfo=UTC) if stamp.tzinfo is None else stamp.astimezone(UTC)
