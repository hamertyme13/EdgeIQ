from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from analytics.game_features import prop_opportunity_context
from analytics.game_model_evaluation import promotion_evidence
from analytics.game_model_registry import (
    GAME_CONTEXT_CHALLENGER_VERSION,
    GAME_HISTORICAL_BASELINE_VERSION,
    GAME_MARKET_CHAMPION_VERSION,
    game_model_registry,
    promotion_decision,
)
from data.providers.espn import fetch_game_times
from repository.repositories.game_prediction_repository import GamePredictionRepository
from services.game_intelligence import _game_on_day, latest_slate_predictions, predict_slate, settle_recent_predictions
from utils.entity_normalization import canonical_matchup_key
from web.schemas.games import GamePropContextPayload

_GAME_TEAM_ALIASES = {
    "LACLIPPERS": "LOSANGELESCLIPPERS",
    "LALAKERS": "LOSANGELESLAKERS",
    "NYKNICKS": "NEWYORKKNICKS",
}


def _game_identity(game: dict) -> tuple[str, str]:
    matchup = canonical_matchup_key(
        f"{game.get('away_team')} @ {game.get('home_team')}"
        if game.get("away_team") and game.get("home_team") else game.get("game"),
        _GAME_TEAM_ALIASES,
    )
    start = game.get("game_start") or game.get("game_time")
    try:
        minute = datetime.fromisoformat(str(start).replace("Z", "+00:00")).astimezone(
            ZoneInfo("America/New_York")
        ).isoformat(timespec="minutes") if start else ""
    except ValueError:
        minute = ""
    return matchup, minute


def _same_game_start(predicted: str, scheduled: str) -> bool:
    if not predicted or not scheduled:
        return True
    return abs(datetime.fromisoformat(predicted) - datetime.fromisoformat(scheduled)) <= timedelta(hours=2)


def slate_payload(sport: str, refresh: bool) -> dict:
    game_day = datetime.now(ZoneInfo("America/New_York")).date()
    rows = predict_slate(sport, persist=True, game_day=game_day) if refresh else latest_slate_predictions(sport, 100, game_day=game_day)
    schedule: list[dict] = []
    schedule_status = "available"
    predicted_games = [_game_identity(row.get("champion") or row.get("challenger") or row) for row in rows]
    predicted_by_matchup: dict[str, list[str]] = {}
    for matchup, start in predicted_games:
        if matchup:
            predicted_by_matchup.setdefault(matchup, []).append(start)
    try:
        seen_games = set(predicted_games)
        for row in fetch_game_times(sport, game_day):
            if not _game_on_day(row.get("game_time"), game_day):
                continue
            matchup, start = _game_identity(row)
            predicted_starts = predicted_by_matchup.get(matchup, [])
            # Feeds can move a kickoff slightly; preserve separate same-team games hours apart.
            already_predicted = any(_same_game_start(predicted, start) for predicted in predicted_starts)
            if matchup and not already_predicted and (matchup, start) not in seen_games:
                schedule.append(row)
                seen_games.add((matchup, start))
    except (RuntimeError, ValueError, OSError):
        schedule_status = "unavailable"
    return {
        "sport": sport.upper(), "game_day": game_day.isoformat(), "games": rows,
        "schedule": schedule, "schedule_status": schedule_status,
        "registry": game_model_registry(), "guaranteed": False,
    }


def prop_context_payload(payload: GamePropContextPayload) -> dict:
    return prop_opportunity_context(payload.sport, payload.stat, payload.team, payload.game_prediction, expected_minutes=payload.expected_minutes, expected_opportunities=payload.expected_opportunities)


def evaluation_payload(model_version: str = "", *, sport: str = "") -> dict:
    all_rows = GamePredictionRepository.latest(sport=sport, limit=5000) if sport else GamePredictionRepository.latest(limit=5000)
    candidate_version = model_version or GAME_CONTEXT_CHALLENGER_VERSION
    evidence = promotion_evidence(all_rows, candidate_version)
    metrics = evidence["metrics"]
    comparisons = {
        label: {
            "candidate": metrics, "baseline": evidence["by_model"][version],
            "holdout_games": evidence["holdout_games"],
            "beats_baseline": metrics[f"beats_{label}_baseline"],
        }
        for label, version in (("market", GAME_MARKET_CHAMPION_VERSION), ("historical", GAME_HISTORICAL_BASELINE_VERSION))
    }
    return {
        "model_version": candidate_version,
        "metrics": metrics,
        "chronological": evidence | {"segments": []},
        "by_model": evidence["by_model"],
        "baseline_comparisons": comparisons,
        "promotion_evidence": evidence,
        "promotion": promotion_decision(evidence["metrics"]),
        "registry": game_model_registry(),
    }


def settlement_payload() -> dict:
    return settle_recent_predictions()


def game_detail_payload(game_id: str) -> dict:
    rows = GamePredictionRepository.latest_for_game(game_id)
    return {"game_id": game_id, "predictions": rows, "registry": game_model_registry(), "guaranteed": False}
