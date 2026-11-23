"""Verified, descriptive NBA points research; never a paid recommendation source."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from math import isfinite, sqrt
from statistics import mean, median, pstdev
from zoneinfo import ZoneInfo

from analytics.nba_points_minutes import minutes_challenger
from analytics.nba_points_participation import nba_points_participation_confirmed
from analytics.nba_points_shot_volume import shot_volume_challenger
from analytics.observed_stat_range import locked_observed_range
from analytics.probabilistic_forecast import PropForecast, forecast_probability_at_line
from analytics.wilson_interval import wilson_interval_95
from services.game_team_features import opponent_points_allowed_context
from utils.entity_normalization import canonical_matchup_key, canonical_person_key

THRESHOLDS = (10, 15, 20, 25, 30, 35)
VERIFIED_SOURCES = ("espn", "nba_api", "balldontlie", "statshawk")
NON_REGULAR_SEASONS = {"preseason", "postseason", "playoffs", "summer_league", "summer league", "exhibition"}
NBA_GAME_TIMEZONE = ZoneInfo("America/New_York")


def verified_opponent_injury_context(
    opponent: str, game_time: object, reports: list[dict], *, now: datetime | None = None,
) -> dict:
    """Show timely official opponent reports without inferring a lineup effect."""
    result: dict = {"status": "unavailable", "reports": [], "retrieved_at": None,
              "note": "Verified current opponent injury reports are unavailable; lineup health is not confirmed."}
    if not opponent or not game_time:
        return result
    try:
        tipoff = datetime.fromisoformat(str(game_time).replace("Z", "+00:00"))
        tipoff = tipoff.replace(tzinfo=UTC) if tipoff.tzinfo is None else tipoff.astimezone(UTC)
    except ValueError:
        return result
    current = now or datetime.now(UTC)
    opponent_key = canonical_person_key(opponent)
    aliases = {"nyk": "ny", "sas": "sa", "gsw": "gs"}
    opponent_key = aliases.get(opponent_key, opponent_key)
    matched = []
    for report in reports:
        team_key = canonical_person_key(report.get("team"))
        if aliases.get(team_key, team_key) != opponent_key:
            continue
        if report.get("source") != "espn_injury_feed" or report.get("verified") is not True:
            continue
        try:
            retrieved = datetime.fromisoformat(str(report["captured_at"]).replace("Z", "+00:00"))
            retrieved = retrieved.replace(tzinfo=UTC) if retrieved.tzinfo is None else retrieved.astimezone(UTC)
        except (KeyError, TypeError, ValueError):
            continue
        if not (current - timedelta(hours=1) <= retrieved <= current <= tipoff):
            continue
        if not report.get("player") or not report.get("status"):
            continue
        matched.append({"player": str(report["player"]), "status": str(report["status"]),
                        "retrieved_at": retrieved.isoformat(), "source": "ESPN injury feed"})
    if not matched:
        return result
    return {"status": "reported", "reports": matched[:12],
            "retrieved_at": max(row["retrieved_at"] for row in matched),
            "note": "Reported availability only; not a confirmed lineup or quantified projection adjustment."}


def nba_points_game_day(value: object) -> str:
    """Use the NBA's Eastern game day for a Research forecast history cutoff."""
    text = str(value or "")
    if len(text) == 10:
        return datetime.fromisoformat(text).date().isoformat()
    stamp = datetime.fromisoformat(text.replace("Z", "+00:00")) if text else datetime.now(UTC)
    stamp = stamp.replace(tzinfo=UTC) if stamp.tzinfo is None else stamp.astimezone(UTC)
    return stamp.astimezone(NBA_GAME_TIMEZONE).date().isoformat()


def _opponent(game: object, team: object) -> str:
    matchup = str(game or "").replace(" ", "").upper()
    team_key = str(team or "").replace(" ", "").upper()
    if "@" not in matchup or not team_key:
        return ""
    away, home = matchup.split("@", 1)
    return home if away == team_key else away if home == team_key else ""


def _screen_games(history: list[dict], game_time: object) -> tuple[list[dict], dict]:
    try:
        target_text = str(game_time or "")
        if len(target_text) == 10:
            target_day = datetime.fromisoformat(nba_points_game_day(target_text)).date()
            target_time = None
        else:
            target_time = datetime.fromisoformat(target_text.replace("Z", "+00:00")) if target_text else datetime.now(UTC)
            target_time = target_time.replace(tzinfo=UTC) if target_time.tzinfo is None else target_time.astimezone(UTC)
            target_day = datetime.fromisoformat(nba_points_game_day(target_time)).date()
    except ValueError:
        target_time = datetime.now(UTC)
        target_day = target_time.astimezone(NBA_GAME_TIMEZONE).date()
    season_year = target_day.year if target_day.month >= 9 else target_day.year - 1
    season_start = f"{season_year}-09-15"
    excluded: Counter[str] = Counter()
    grouped: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for row in history:
        day = str(row.get("game_date") or "")[:10]
        if not day or not season_start <= day < target_day.isoformat():
            excluded["outside_pregame_season"] += 1
            continue
        if target_time is not None and row.get("imported_at"):
            try:
                imported_at = datetime.fromisoformat(str(row["imported_at"]).replace("Z", "+00:00"))
                imported_at = imported_at.replace(tzinfo=UTC) if imported_at.tzinfo is None else imported_at.astimezone(UTC)
            except ValueError:
                excluded["invalid_import_timestamp"] += 1
                continue
            if imported_at >= target_time:
                excluded["imported_after_tipoff"] += 1
                continue
        if str(row.get("status") or "played").lower() != "played":
            excluded["not_played"] += 1
            continue
        if not str(row.get("source") or "").lower().startswith(VERIFIED_SOURCES):
            excluded["unverified_source"] += 1
            continue
        try:
            points = float(row["actual"])
        except (KeyError, TypeError, ValueError):
            excluded["invalid_points"] += 1
            continue
        if not isfinite(points) or not 0 <= points <= 100:
            excluded["implausible_points"] += 1
            continue
        if not nba_points_participation_confirmed(row):
            excluded["participation_unverified"] += 1
            continue
        game_key = canonical_matchup_key(row.get("game"), {"SAS": "SA", "GSW": "GS", "NYK": "NY"})
        if "@" not in game_key:
            excluded["missing_matchup"] += 1
            continue
        grouped[(day, game_key)].append({**row, "actual": points})
    games = []
    for _key, rows in grouped.items():
        season_labels = {str(row.get("season_type") or "").lower() for row in rows}
        if season_labels.issubset(NON_REGULAR_SEASONS):
            excluded["other_season"] += len(rows)
            continue
        if season_labels.intersection(NON_REGULAR_SEASONS):
            excluded["conflicting_season_type"] += len(rows)
            continue
        if len({row["actual"] for row in rows}) != 1:
            excluded["conflicting_final"] += len(rows)
            continue
        excluded["matching_duplicate"] += len(rows) - 1
        # Prefer explicit regular-season provenance over an otherwise identical unlabeled final.
        games.append(max(rows, key=lambda row: (str(row.get("season_type") or "").lower() == "regular", str(row.get("imported_at") or ""))))
    games.sort(key=lambda row: (str(row.get("game_date") or ""), canonical_matchup_key(row.get("game"))), reverse=True)
    imported = [str(row.get("imported_at")) for row in games if row.get("imported_at")]
    return games, {
        "screened_rows": len(history),
        "accepted_games": len(games),
        "excluded": dict(sorted(excluded.items())),
        "latest_stored_final_at": max(imported, default=None),
        "accepted_sources": dict(sorted(Counter(str(row.get("source") or "") for row in games).items())),
    }


def _eligible_games(history: list[dict], game_time: object) -> list[dict]:
    return _screen_games(history, game_time)[0]


def verified_nba_points_research_history(history: list[dict], game_time: object) -> list[dict]:
    """Provide the Research forecast with the same screened finals as its points pane."""
    return _eligible_games(history, game_time)


def _summary(rows: list[dict], threshold: float, *, inclusive: bool) -> dict:
    values = [row["actual"] for row in rows]
    wins = sum(value >= threshold if inclusive else value > threshold for value in values)
    pushes = 0 if inclusive else sum(value == threshold for value in values)
    decisions = len(values) - pushes
    return {
        "hits": wins,
        "games": len(values),
        "pushes": pushes,
        "decisions": decisions,
        "hit_rate": round(100 * wins / decisions, 1) if decisions else None,
        "interval_95": wilson_interval_95(wins, decisions),
        "average": round(mean(values), 2) if values else None,
        "median": round(median(values), 2) if values else None,
        "standard_deviation": round(pstdev(values), 2) if len(values) > 1 else None,
    }


def _chronological_baselines(games: list[dict]) -> dict:
    actuals = [row["actual"] for row in reversed(games)]
    if len(actuals) < 6:
        return {
            "evaluated_games": 0,
            "status": "At least six verified regular-season games are needed for a chronological baseline.",
        }
    errors: dict[str, list[float]] = {"prior_5_average": [], "prior_season_average": []}
    for index in range(5, len(actuals)):
        actual = actuals[index]
        errors["prior_5_average"].append(mean(actuals[index - 5:index]) - actual)
        errors["prior_season_average"].append(mean(actuals[:index]) - actual)
    return {
        "evaluated_games": len(errors["prior_5_average"]),
        "status": "Descriptive prior-to-game regular-season baselines; no sportsbook price or champion comparison.",
        "baselines": {
            name: {
                "mae": round(mean(abs(error) for error in values), 2),
                "rmse": round(sqrt(mean(error * error for error in values)), 2),
            }
            for name, values in errors.items()
        },
        "brier_score": None,
        "note": "Every test game uses only earlier finals. Baseline errors do not validate an exact-line probability.",
    }


def _minutes_challenger(games: list[dict]) -> dict:
    return minutes_challenger(games)


def _observed_scoring_spread(forecast: PropForecast | None, verified_model: bool) -> dict | None:
    if not verified_model or forecast is None:
        return None
    distribution = forecast.distribution or {}
    spread = locked_observed_range({
        "source": forecast.source, "sample_size": forecast.sample_size,
        "distribution": distribution,
    })
    if spread is None or spread[3] > 100:
        return None
    try:
        median_value = float(distribution["median"])
    except (KeyError, TypeError, ValueError):
        return None
    if not isfinite(median_value) or not spread[1] <= median_value <= spread[2]:
        return None
    return {
        "sample_size": min(forecast.sample_size, 15),
        "p10": spread[0], "p25": spread[1], "median": median_value,
        "p75": spread[2], "p90": spread[3],
        "label": "Observed recent scoring spread, not a calibrated next-game prediction interval.",
    }


def build_nba_points_intelligence(
    history: list[dict],
    *,
    line: float | None,
    forecast: PropForecast | None,
    opponent: str,
    game_time: object = None,
    team_games: list[dict] | None = None,
) -> dict:
    games, reliability = _screen_games(history, game_time)
    regular_games = sum(str(row.get("season_type") or "").lower() == "regular" for row in games)
    unverified_games = len(games) - regular_games
    windows: dict[str, list[dict]] = {
        "last_5": games[:5],
        "last_10": games[:10],
        "last_20": games[:20],
        "season": games,
        "verified_season": [row for row in games if str(row.get("season_type") or "").lower() == "regular"],
        "home": [row for row in games if _opponent(row.get("game"), row.get("team"))
                 and str(row.get("game") or "").replace(" ", "").upper().endswith("@" + str(row.get("team") or "").upper())],
        "away": [row for row in games if _opponent(row.get("game"), row.get("team"))
                 and str(row.get("game") or "").replace(" ", "").upper().startswith(str(row.get("team") or "").upper() + "@")],
        "opponent": [row for row in games if opponent and _opponent(row.get("game"), row.get("team")) == opponent],
    }
    thresholds: dict[str, dict] = {
        name: {
            "games": len(rows),
            "regular_games": sum(str(row.get("season_type") or "").lower() == "regular" for row in rows),
            "unverified_games": sum(str(row.get("season_type") or "").lower() != "regular" for row in rows),
            "thresholds": [{"points": threshold, **_summary(rows, threshold, inclusive=True)} for threshold in THRESHOLDS],
            "custom_line": _summary(rows, float(line), inclusive=False) if line is not None else None,
        }
        for name, rows in windows.items()
    }
    values = [row["actual"] for row in games[:20]]
    recent_verified_finals = [
        {
            "game_date": str(row.get("game_date") or "")[:10],
            "game": str(row.get("game") or ""),
            "points": row["actual"],
            "source": str(row.get("source") or ""),
            "imported_at": row.get("imported_at"),
        }
        for row in windows["verified_season"][:5]
    ]
    variability = round(pstdev(values) / mean(values), 3) if len(values) > 1 and mean(values) > 0 else None
    conflicting_evidence = any(
        reliability["excluded"].get(reason, 0)
        for reason in ("conflicting_final", "conflicting_season_type")
    )
    verified_model = bool(
        forecast and forecast.source == "verified_history_distribution" and not conflicting_evidence
    )
    over = forecast_probability_at_line(forecast, float(line), "Over", "Points") if verified_model and forecast is not None and line is not None else None
    under = forecast_probability_at_line(forecast, float(line), "Under", "Points") if verified_model and forecast is not None and line is not None else None
    head_to_head = thresholds["opponent"]["custom_line"] if line is not None else None
    team_defense = opponent_points_allowed_context(opponent, str(game_time or ""), team_games or [])
    return {
        "status": "research_only",
        "sample_size": len(games),
        "data_reliability": reliability,
        "season_provenance": {
            "regular_games": regular_games,
            "unverified_games": unverified_games,
            "status": "verified_regular" if not unverified_games else "season_type_unverified",
        },
        "data_quality": (
            "Season unverified" if unverified_games else
            "Developing" if len(games) >= 10 else "Thin history" if games else "Unavailable"
        ),
        "thresholds": thresholds,
        "recent_verified_finals": recent_verified_finals,
        "consistency": {
            "coefficient_of_variation": variability,
            "description": "Last 20 points standard deviation divided by average; lower means less variation. Not a hit probability.",
        },
        "validation": _chronological_baselines(windows["verified_season"]),
        "minutes_challenger": _minutes_challenger(games),
        "shot_volume_challenger": shot_volume_challenger(games),
        "matchup": {
            "opponent": opponent or None,
            "head_to_head_games": len(windows["opponent"]),
            "head_to_head_over_rate": head_to_head["hit_rate"] if head_to_head else None,
            "advantage_score": team_defense["advantage_score"],
            "defensive_rank": team_defense["defensive_rank"],
            "team_points_allowed": team_defense,
            "status": (
                "Opponent team defense compared with qualifying NBA teams; this is not a player hit probability."
                if team_defense["advantage_score"] is not None else
                "Opponent needs enough comparable verified games and an unambiguous team identity for a defense ranking."
                if team_defense["rank_unavailable_reason"] == "opponent_sample" and team_defense["sample_size"] else
                "Verified team points allowed available; league comparison needs more teams and position-specific defense is unvalidated."
                if team_defense["sample_size"] else
                "Opponent defensive evidence unavailable; head-to-head is descriptive only."
            ),
        },
        "projection": {
            "expected_points": forecast.projection if verified_model and forecast is not None else None,
            "over_probability": over,
            "under_probability": under,
            "observed_scoring_spread": _observed_scoring_spread(forecast, verified_model),
            "uncertainty_level": (forecast.distribution or {}).get("uncertainty_level") if verified_model and forecast else None,
            "uncertainty_drivers": list((forecast.distribution or {}).get("uncertainty_drivers") or []) if verified_model and forecast else [],
            "source": forecast.source if forecast else "unavailable",
            "model_version": forecast.model_version if forecast else None,
            "note": (
                "Research forecast withheld because stored finals disagree. The production forecast is unchanged."
                if conflicting_evidence else
                "Existing EdgeIQ forecast shown separately from historical hit rates. No model override or verified EV claim."
            ),
        },
        "market": {"status": "No Validated Edge", "ev": None, "reason": "Exact over/under prices and validated model edge are required."},
        "explanation": (
            f"{len(games)} verified games in the tracked NBA season window are available. "
            + (f"Against {opponent}, {len(windows['opponent'])} historical games are available. " if opponent else "")
            + "Historical hit rates describe past results; the forecast is a separate estimate. "
            + (f"{unverified_games} historical games lack confirmed season type; those tracked-window rates are not regular-season-only. " if unverified_games else "All included games have confirmed regular-season provenance. ")
            + "Team defensive context is descriptive; exact-price value is not verified here."
        ),
    }
