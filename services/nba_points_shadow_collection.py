"""Prospective, paper-only NBA Points forecasts from the archived provider board."""

from __future__ import annotations

import logging
from collections import Counter, defaultdict
from contextlib import suppress
from datetime import UTC, date, datetime
from time import monotonic

from analytics.probabilistic_forecast import forecast_prop
from data.providers.espn import fetch_game_times
from repository.repositories.board_offer_repository import BoardOfferRepository
from repository.repositories.final_stats_repository import _game_key
from repository.repositories.model_rehabilitation_repository import ModelRehabilitationRepository
from repository.repositories.nba_player_team_repository import recent_official_nba_teams
from repository.repositories.team_history_repository import TeamHistoryRepository
from services.game_team_features import NBA_DEFENSE_CONTEXT_VERSION, opponent_points_allowed_context
from utils.entity_normalization import canonical_matchup_key, canonical_person_key
from utils.time import iso_utc, utc_now

_log = logging.getLogger(__name__)
BOARD_VERSION_PREFIX = "nba-points-board/"


def _opponent(offer: dict) -> str:
    matchup = str(offer.get("game") or "").replace(" ", "").upper().split("@")
    team = canonical_person_key(offer.get("team"))
    if len(matchup) != 2 or not team:
        return ""
    if canonical_person_key(matchup[0]) == team:
        return matchup[1]
    if canonical_person_key(matchup[1]) == team:
        return matchup[0]
    return ""


def needs_pregame_retry(cohort: dict, eastern_hour: int) -> bool:
    return not cohort.get("complete", False) and 0 <= eastern_hour < 22


def _screen_official_schedule(candidates: list[dict], games: list[dict] | None) -> tuple[list[dict], int]:
    if games is None:
        return [{**offer, "schedule_evidence": "unavailable"} for offer in candidates], 0
    scheduled = {_game_key(game.get("game")) for game in games}
    accepted = [
        {**offer, "schedule_evidence": "official_matchup_verified"}
        for offer in candidates if _game_key(offer.get("game")) in scheduled
    ]
    return accepted, len(candidates) - len(accepted)


def screen_recent_player_teams(candidates: list[dict], history: dict[str, list[dict]]) -> tuple[list[dict], list[dict]]:
    """Withhold only repeated, recent official evidence for a different team."""
    accepted = []
    held = []
    for offer in candidates:
        rows = history.get(canonical_person_key(offer.get("player")), [])
        offered_team = canonical_matchup_key(offer.get("team"))
        try:
            captured = datetime.fromisoformat(str(offer["board_captured_at"]).replace("Z", "+00:00"))
            captured = captured.replace(tzinfo=UTC) if captured.tzinfo is None else captured.astimezone(UTC)
        except (KeyError, TypeError, ValueError):
            accepted.append(offer)
            continue
        available: dict[str, set[str]] = defaultdict(set)
        for row in rows:
            imported = row.get("imported_at")
            day = str(row.get("game_date") or "")
            team = canonical_matchup_key(row.get("team"))
            if not isinstance(imported, datetime) or not day or not team:
                continue
            imported = imported.replace(tzinfo=UTC) if imported.tzinfo is None else imported.astimezone(UTC)
            if imported < captured:
                available[day].add(team)
        recent = sorted(available, reverse=True)[:3]
        observed = set().union(*(available[day] for day in recent))
        if offered_team and len(recent) >= 2 and len(observed) == 1 and offered_team not in observed:
            held.append({
                "board_observation_id": offer.get("board_observation_id"),
                "reason": "recent_official_player_team_conflict",
                "offered_team": offer.get("team"),
                "official_team": next(iter(observed)),
                "official_games": len(recent),
            })
        else:
            accepted.append(offer)
    return accepted, held


def collect_nba_points_shadow(*, max_player_games: int = 250, max_runtime_seconds: int = 120) -> dict:
    board = BoardOfferRepository.nba_points_shadow_candidates()
    schedule_status = "verified"
    try:
        official_games = fetch_game_times("NBA", date.fromisoformat(board["day"])) if board["candidates"] else []
    except (RuntimeError, ValueError, OSError):
        official_games = None
        schedule_status = "unavailable"
    candidates, excluded_unscheduled = _screen_official_schedule(board["candidates"], official_games)
    try:
        team_history = recent_official_nba_teams(date.fromisoformat(board["day"]), as_of=utc_now()) if candidates else {}
        team_history_status = "available"
    except Exception:
        _log.exception("NBA player-team evidence unavailable; shadow candidates remain unverified")
        team_history = {}
        team_history_status = "unavailable"
    candidates, team_conflicts = screen_recent_player_teams(candidates, team_history)
    budget = max(1, min(int(max_player_games), 500))
    runtime_budget = max(5, min(int(max_runtime_seconds), 150))
    started = monotonic()
    evidence_as_of = iso_utc(utc_now())
    team_games_by_start: dict[str, list[dict]] = {}
    grouped: dict[str, list[dict]] = defaultdict(list)
    failed = 0
    qualified = 0
    forecast_sources: Counter[str] = Counter()
    challenger_statuses: dict[str, Counter[str]] = {
        "minutes": Counter(),
        "shot_volume": Counter(),
    }
    verified_game_counts: Counter[int] = Counter()
    timed_out = False
    captured = ModelRehabilitationRepository.nba_points_board_captured_player_games(board["day"])
    remaining = [
        offer for offer in candidates
        if (canonical_person_key(offer.get("player")), str(offer.get("game_time") or "")) not in captured
    ]
    for offer in remaining[:budget]:
        if monotonic() - started >= runtime_budget:
            timed_out = True
            break
        try:
            forecast = forecast_prop(
                offer["player"], "NBA", "Points", offer["line"], "Over",
                game_time=offer["game_time"], team=offer["team"], game=offer["game"],
            )
        except Exception:
            failed += 1
            _log.exception("NBA Points shadow forecast failed for board observation %s", offer["board_observation_id"])
            continue
        version = f"{BOARD_VERSION_PREFIX}{forecast.model_version}"
        snapshot = forecast.snapshot()
        opponent = _opponent(offer)
        if opponent and isinstance(snapshot, dict):
            game_start = str(offer.get("game_time") or "")
            try:
                if game_start not in team_games_by_start:
                    team_games_by_start[game_start] = TeamHistoryRepository.before(
                        "NBA", game_start, as_of=evidence_as_of,
                    )
                defense = opponent_points_allowed_context(opponent, game_start, team_games_by_start[game_start])
                snapshot = {
                    **snapshot,
                    "features": {
                        **(snapshot.get("features") or {}),
                        "nba_points_opponent_defense": {
                            "model_version": NBA_DEFENSE_CONTEXT_VERSION,
                            "shadow_only": True,
                            "evidence_as_of": evidence_as_of,
                            "opponent": opponent,
                            "advantage_score": defense["advantage_score"],
                            "defensive_rank": defense["defensive_rank"],
                            "ranked_teams": defense["ranked_teams"],
                            "opponent_sample_size": defense["sample_size"],
                            "league_game_count": len(team_games_by_start[game_start]),
                            "source_games": defense["source_games"],
                        },
                    },
                }
            except Exception:
                _log.exception("NBA Points pregame defense context unavailable for board observation %s", offer["board_observation_id"])
        forecast_source = str(snapshot.get("source") or "unknown")
        forecast_sources[forecast_source] += 1
        qualified += forecast_source == "verified_history_distribution"
        features = snapshot.get("features") or {}
        for name, feature_key in (("minutes", "nba_points_minutes_shadow"),
                                  ("shot_volume", "nba_points_shot_volume_shadow")):
            evidence = features.get(feature_key) if isinstance(features, dict) else None
            status = str(evidence.get("status") or "not_recorded") if isinstance(evidence, dict) else "not_recorded"
            challenger_statuses[name][status] += 1
        if forecast_source == "market_prior":
            with suppress(TypeError, ValueError):
                verified_game_counts[int((snapshot.get("features") or {}).get("verified_games") or 0)] += 1
        grouped[version].append({
            **offer,
            "projection": forecast.projection,
            "probability": forecast.probability,
            "forecast_snapshot": snapshot,
            "forecast_model_version": forecast.model_version,
            "cohort_origin": "trackable_standard_board",
        })
    queued = 0
    created = 0
    for version, rows in grouped.items():
        result = ModelRehabilitationRepository.queue_shadow(
            rows, model_version=version, target=None, cohort_date=board["day"],
        )
        queued += result["queued"]
        created += result["created"]
    complete = (
        bool(candidates or team_conflicts) and not board["scan_limit_reached"]
        and len(remaining) <= budget and failed == 0 and not timed_out
        and created == sum(len(rows) for rows in grouped.values())
    )
    cohort_summary = ModelRehabilitationRepository.nba_points_board_cohort_summary(board["day"])
    return {
        "day": board["day"],
        "schedule_status": schedule_status,
        "team_history_status": team_history_status,
        "excluded_unscheduled": excluded_unscheduled,
        "held_player_team_conflicts": len(team_conflicts),
        "player_team_conflict_examples": team_conflicts[:10],
        "status": (
            "held_player_team_conflicts" if team_conflicts and not candidates else
            "captured" if complete else "partial" if candidates
            else "no_official_game_match" if excluded_unscheduled else "no_fresh_trackable_board"
        ),
        "candidates": len(candidates),
        "previously_captured": len(candidates) - len(remaining),
        "remaining_uncaptured": max(0, len(remaining) - created),
        "forecasted": sum(len(rows) for rows in grouped.values()),
        "qualified_forecasts": qualified,
        **cohort_summary,
        "forecast_sources": dict(sorted(forecast_sources.items())),
        "challenger_statuses": {
            name: dict(sorted(statuses.items())) for name, statuses in challenger_statuses.items()
        },
        "market_prior_verified_game_counts": dict(sorted(verified_game_counts.items())),
        "qualification_note": (
            "Recent pre-capture official player-game evidence conflicts with the offered teams; the offers were held for review."
            if team_conflicts and not candidates else
            "Archived provider matchups were absent from the official NBA schedule; no shadow forecasts were queued."
            if excluded_unscheduled and not candidates else
            "No fresh, trackable NBA Points board was available."
            if not candidates else
            "All current player-games were already captured in the prospective shadow cohort."
            if not remaining else
            "The board was captured, but no history-based forecast qualified. Market-prior observations remain shadow-only until each player has at least five verified regular-season games."
            if candidates and qualified == 0 and forecast_sources.get("market_prior") else
            "Qualified forecasts remain research-only until chronological outcomes support them."
        ),
        "created": created,
        "queued": queued,
        "failed": failed,
        "timed_out": timed_out,
        "complete": complete,
        "source": "Fresh, standard, end-to-end-trackable NBA Points board offers; one Over line per player-game.",
    }
