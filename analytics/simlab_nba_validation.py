"""Chronological comparison of SimLab NBA counting-stat baselines."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime
from math import exp, floor, isfinite, log
from statistics import fmean

from analytics.simlab_nba import (
    EXTENDED_MATCHUP_DAYS,
    MATCHUP_HALF_LIFE_DAYS,
    NBA_COUNT_MARKETS,
    NBAObservation,
    build_nba_count_inputs,
)


@dataclass(frozen=True)
class NBATarget:
    player_id: str
    game_id: str
    market: str
    forecast_at: datetime
    game_start: datetime
    line: float
    snapshot_id: str = ""
    opponent: str = ""


def _outcome(value: float, line: float) -> str:
    return "over" if value > line else "under" if value < line else "push"


def _poisson_probabilities(rate: float, line: float) -> dict:
    # At rates <= 100, the tail past 1000 is below floating-point resolution.
    if line > 1000:
        return {"under": 1.0, "push": 0.0, "over": 0.0}
    last = floor(line)
    mass = exp(-rate)
    total = mass
    for value in range(1, last + 1):
        mass *= rate / value
        total += mass
    push = mass if line == last else 0.0
    return {"under": max(0.0, min(1.0 - push, total - push)), "push": push,
            "over": max(0.0, 1.0 - total)}


def paired_minutes_probabilities(models: dict, evidence: dict, line: float) -> dict:
    if "minutes_adjusted" not in models:
        return {}
    return {
        "paired_poisson": _poisson_probabilities(evidence["minutes_model"]["unadjusted_mean"], line),
        "minutes_adjusted": _poisson_probabilities(models["minutes_adjusted"].parameters[0], line),
    }


def paired_usage_probabilities(models: dict, evidence: dict, line: float) -> dict:
    if "usage_adjusted" not in models:
        return {}
    return {
        "paired_minutes": _poisson_probabilities(evidence["usage_model"]["paired_minutes_mean"], line),
        "usage_adjusted": _poisson_probabilities(models["usage_adjusted"].parameters[0], line),
    }


def paired_matchup_forecast(
    models: dict, evidence: dict, line: float, opponent: str, *, extended: bool = False,
) -> tuple[dict, dict]:
    """Adjust the Poisson mean while leaving the 15-game baseline intact."""
    history = evidence["extended_matchup_history" if extended else "count_history"]
    matched = [row for row in history if row["opponent"] == opponent] if opponent else []
    if len(matched) < 2:
        return {}, {}
    baseline = models["poisson"].parameters[0]
    weights = ([2 ** (-row["age_days"] / MATCHUP_HALF_LIFE_DAYS) for row in matched] if extended
               else [0.93 ** index for index in range(len(matched))])
    weight_sum = sum(weights)
    matchup_mean = sum(row["value"] * weight for row, weight in zip(matched, weights, strict=True)) / weight_sum
    effective_games = weight_sum if extended else len(matched)
    weight = min(0.30, 0.40 * effective_games / (effective_games + 3))
    adjusted = baseline + weight * (matchup_mean - baseline)
    challenger = "extended_matchup_adjusted" if extended else "matchup_adjusted"
    recency = {
        "lookback_days": EXTENDED_MATCHUP_DAYS, "half_life_days": MATCHUP_HALF_LIFE_DAYS,
        "decayed_game_weight": weight_sum,
        "opponent_ages_days": [row["age_days"] for row in matched],
    } if extended else {}
    return {
        "paired_poisson": _poisson_probabilities(baseline, line),
        challenger: _poisson_probabilities(adjusted, line),
    }, {
        "opponent": opponent, "opponent_games": len(matched),
        "opponent_game_ids": [row["game_id"] for row in matched], "game_ids": evidence["game_ids"],
        "adjustment_weight": weight, "opponent_mean": matchup_mean,
        "unadjusted_mean": baseline, "projected_mean": adjusted,
        **recency,
    }


def evaluate_nba_baselines(
    observations: list[NBAObservation], targets: list[NBATarget], *, include_smoothed: bool = False,
) -> dict:
    """Score exact distributions on later games; never use target results as features."""
    histories = defaultdict(list)
    results = defaultdict(list)
    for row in observations:
        histories[row.player_id, row.market].append(row)
        results[row.player_id, row.market, row.game_id].append(row)
    seen = set()
    scored = defaultdict(list)
    scored_by_game = defaultdict(lambda: defaultdict(list))
    minutes_comparison = defaultdict(list)
    usage_comparison = defaultdict(list)
    market_players = defaultdict(set)
    market_games = defaultdict(set)
    market_outcomes = defaultdict(Counter)
    forecast_results = []
    excluded = Counter()
    excluded_forecasts = []

    def exclude(target: NBATarget, reason: str) -> None:
        excluded[reason] += 1
        excluded_forecasts.append({
            "snapshot_id": target.snapshot_id, "player_id": target.player_id,
            "game_id": target.game_id, "market": target.market, "reason": reason,
        })

    for target in targets:
        key = (target.player_id, target.market, target.game_id)
        if (not all(key) or target.market not in NBA_COUNT_MARKETS or not isfinite(target.line) or target.line < 0
                or target.forecast_at.utcoffset() is None or target.game_start.utcoffset() is None
                or target.forecast_at >= target.game_start):
            exclude(target, "invalid_target")
            continue
        if key in seen:
            exclude(target, "duplicate_player_game_market")
            continue
        seen.add(key)
        actuals = {
            row.value for row in results[key]
            if row.verified is True and row.game_start == target.game_start
            and row.available_at.utcoffset() is not None and row.available_at > target.game_start
            and type(row.value) is int and 0 <= row.value <= 100
        }
        if len(actuals) != 1:
            exclude(target, "missing_or_conflicting_final")
            continue
        prior = [row for row in histories[target.player_id, target.market] if row.game_id != target.game_id]
        try:
            models, evidence = build_nba_count_inputs(
                prior, player_id=target.player_id, market=target.market,
                forecast_at=target.forecast_at, line=target.line, seed=0,
            )
        except ValueError:
            exclude(target, "thin_prior_history")
            continue
        actual = next(iter(actuals))
        final = _outcome(actual, target.line)
        counts = Counter(_outcome(value, target.line) for value in models["empirical"].parameters)
        poisson = _poisson_probabilities(models["poisson"].parameters[0], target.line)
        forecasts = {"empirical": {key: counts[key] / evidence["samples"] for key in poisson},
                     "poisson": poisson}
        if include_smoothed:
            # A fixed two-game Poisson prior reduces overconfidence in sparse empirical tails.
            forecasts["smoothed_empirical"] = {
                key: (counts[key] + 2 * probability) / (evidence["samples"] + 2)
                for key, probability in poisson.items()
            }
        market_players[target.market].add(target.player_id)
        market_games[target.market].add(target.game_id)
        market_outcomes[target.market][final] += 1
        forecast_results.append({
            "snapshot_id": target.snapshot_id, "player_id": target.player_id, "game_id": target.game_id,
            "market": target.market, "line": target.line, "actual": actual, "outcome": final,
            "forecast_at": target.forecast_at.isoformat(), "prior_games": evidence["samples"],
            "probabilities": forecasts,
        })
        if "minutes_adjusted" in models:
            minutes = evidence["minutes_model"]
            comparison = paired_minutes_probabilities(models, evidence, target.line)
            forecast_results[-1]["minutes_comparison"] = {**minutes, "probabilities": comparison}
            for name, probabilities in comparison.items():
                minutes_comparison[target.market, name].append((
                    sum((p - int(key == final)) ** 2 for key, p in probabilities.items()),
                    -log(max(probabilities[final], 1e-15)),
                ))
        if "usage_adjusted" in models:
            usage = evidence["usage_model"]
            comparison = paired_usage_probabilities(models, evidence, target.line)
            forecast_results[-1]["usage_comparison"] = {**usage, "probabilities": comparison}
            for name, probabilities in comparison.items():
                usage_comparison[target.market, name].append((
                    sum((p - int(key == final)) ** 2 for key, p in probabilities.items()),
                    -log(max(probabilities[final], 1e-15)),
                ))
        for name, probabilities in forecasts.items():
            losses = (
                sum((p - int(key == final)) ** 2 for key, p in probabilities.items()),
                -log(max(probabilities[final], 1e-15)),
            )
            scored[target.market, name].append(losses)
            scored_by_game[target.market, name][target.game_id].append(losses)
    return {
        "research_only": True, "excluded": dict(excluded), "forecast_results": forecast_results,
        "excluded_forecasts": excluded_forecasts,
        "usage_comparison_scores": [
            {"market": market, "model": name, "samples": len(rows),
             "brier": fmean(row[0] for row in rows), "log_loss": fmean(row[1] for row in rows)}
            for (market, name), rows in sorted(usage_comparison.items())
        ],
        "minutes_comparison_scores": [
            {"market": market, "model": name, "samples": len(rows),
             "brier": fmean(row[0] for row in rows), "log_loss": fmean(row[1] for row in rows)}
            for (market, name), rows in sorted(minutes_comparison.items())
        ],
        "coverage": [
            {"market": market, "players": len(market_players[market]),
             "games": len(market_games[market]), "outcomes": dict(market_outcomes[market])}
            for market in sorted(market_games)
        ],
        "scores": [
            {"market": market, "model": name, "samples": len(rows),
             "brier": sum(row[0] for row in rows) / len(rows),
             "log_loss": sum(row[1] for row in rows) / len(rows)}
            for (market, name), rows in sorted(scored.items())
        ],
        "game_weighted_scores": [
            {"market": market, "model": name, "games": len(games),
             "brier": sum(sum(row[0] for row in rows) / len(rows) for rows in games.values()) / len(games),
             "log_loss": sum(sum(row[1] for row in rows) / len(rows) for rows in games.values()) / len(games)}
            for (market, name), games in sorted(scored_by_game.items())
        ],
    }
