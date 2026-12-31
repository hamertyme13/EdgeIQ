"""Point-in-time inputs for NBA player counting-stat research."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from math import isfinite
from statistics import fmean

from analytics.simlab import SimulationInput

NBA_COUNT_MARKETS = frozenset({"points", "rebounds", "assists"})
EXTENDED_MATCHUP_DAYS = 60
MATCHUP_HALF_LIFE_DAYS = 30


@dataclass(frozen=True)
class NBAObservation:
    game_id: str
    player_id: str
    market: str
    game_start: datetime
    available_at: datetime
    value: int
    verified: bool
    minutes: float | None = None
    usage_pct: float | None = None
    opponent: str = ""
    season_type: str = ""


def build_nba_count_inputs(
    observations: list[NBAObservation], *, player_id: str, market: str,
    forecast_at: datetime, line: float, seed: int, iterations: int = 10_000,
    extended_matchup: bool = False,
) -> tuple[dict[str, SimulationInput], dict]:
    """Freeze up to 15 verified games, using the earliest known row per game."""
    if not player_id or market not in NBA_COUNT_MARKETS or forecast_at.utcoffset() is None:
        raise ValueError("NBA count forecasts require a player, supported market, and timezone-aware cutoff.")
    if not isfinite(line) or line < 0:
        raise ValueError("NBA counting-stat lines must be finite and nonnegative.")
    eligible: dict[str, NBAObservation] = {}
    conflicts: set[str] = set()
    minutes_by_game: dict[str, set[float]] = {}
    usage_by_game: dict[str, set[float]] = {}
    opponents_by_game: dict[str, set[str]] = {}
    seasons_by_game: dict[str, set[str]] = {}
    for row in observations:
        if (row.player_id != player_id or row.market != market or row.verified is not True
                or not row.game_id or type(row.value) is not int or not 0 <= row.value <= 100
                or row.game_start.utcoffset() is None or row.available_at.utcoffset() is None
                or not row.game_start < row.available_at < forecast_at):
            continue
        prior = eligible.get(row.game_id)
        if prior and (prior.value != row.value or prior.game_start != row.game_start):
            conflicts.add(row.game_id)
        if prior is None or row.available_at < prior.available_at:
            eligible[row.game_id] = row
        if row.opponent:
            opponents_by_game.setdefault(row.game_id, set()).add(row.opponent)
        if extended_matchup and row.season_type:
            seasons_by_game.setdefault(row.game_id, set()).add(row.season_type)
        if type(row.minutes) in (int, float) and 0 < row.minutes <= 70:
            minutes_by_game.setdefault(row.game_id, set()).add(row.minutes)
            if type(row.usage_pct) in (int, float) and 0 <= row.usage_pct <= 100:
                usage_by_game.setdefault(row.game_id, set()).add(row.usage_pct)
    ordered = sorted(
        (row for key, row in eligible.items() if key not in conflicts),
        key=lambda row: (row.game_start, row.game_id), reverse=True,
    )
    recent = ordered[:15]
    if len(recent) < 5:
        raise ValueError("At least five verified prior games are required for NBA count research.")
    values = tuple(float(row.value) for row in recent)
    models = {
        "empirical": SimulationInput("empirical", values, line, seed, iterations),
        "poisson": SimulationInput("poisson", (fmean(values),), line, seed, iterations),
    }
    evidence = {
        "sport": "NBA", "player_id": player_id, "market": market,
        "forecast_at": forecast_at.isoformat(), "samples": len(recent),
        "game_ids": [row.game_id for row in recent], "conflicting_games_excluded": len(conflicts),
        "research_only": True,
        "count_history": [
            {"game_id": row.game_id, "value": row.value, "opponent": (
                next(iter(opponents_by_game[row.game_id])) if len(opponents_by_game.get(row.game_id, ())) == 1 else ""
            )}
            for row in recent
        ],
    }
    if extended_matchup:
        earliest = forecast_at - timedelta(days=EXTENDED_MATCHUP_DAYS)
        evidence["extended_matchup_history"] = [
            {
                "game_id": row.game_id,
                "value": row.value,
                "opponent": next(iter(opponents_by_game[row.game_id])),
                "age_days": (forecast_at - row.game_start) / timedelta(days=1),
            }
            for row in ordered
            if row.game_start >= earliest and seasons_by_game.get(row.game_id) == {"regular"}
            and len(opponents_by_game.get(row.game_id, ())) == 1
        ]
    paired = [row for row in recent if len(minutes_by_game.get(row.game_id, ())) == 1]
    if len(paired) >= 5:
        minutes = [next(iter(minutes_by_game[row.game_id])) for row in paired]
        expected_minutes = fmean(minutes[:5])
        rate = sum(row.value for row in paired) / sum(minutes)
        models["minutes_adjusted"] = SimulationInput("poisson", (expected_minutes * rate,), line, seed, iterations)
        evidence["minutes_model"] = {
            "expected_minutes": expected_minutes, "production_per_minute": rate,
            "unadjusted_mean": fmean(row.value for row in paired),
            "paired_games": len(paired), "game_ids": [row.game_id for row in paired],
        }
    if market == "points":
        usage_games = [row for row in paired if len(usage_by_game.get(row.game_id, ())) == 1]
        if len(usage_games) >= 5:
            minutes = [next(iter(minutes_by_game[row.game_id])) for row in usage_games]
            usage = [next(iter(usage_by_game[row.game_id])) for row in usage_games]
            historical_usage = sum(m * u for m, u in zip(minutes, usage, strict=True)) / sum(minutes)
            if historical_usage > 0:
                expected_usage = fmean(usage[:5])
                minutes_only = fmean(minutes[:5]) * sum(row.value for row in usage_games) / sum(minutes)
                adjusted = minutes_only * expected_usage / historical_usage
                if 0 <= minutes_only <= 100 and 0 <= adjusted <= 100:
                    models["usage_adjusted"] = SimulationInput("poisson", (adjusted,), line, seed, iterations)
                    evidence["usage_model"] = {
                        "expected_usage_pct": expected_usage, "historical_usage_pct": historical_usage,
                        "paired_minutes_mean": minutes_only,
                        "game_ids": [row.game_id for row in usage_games],
                    }
    return models, evidence
