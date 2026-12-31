"""Freeze paired NBA research forecasts before tipoff and score without refitting."""

import argparse
import json
from collections import Counter, defaultdict
from datetime import UTC, datetime
from math import isclose, isfinite, log
from pathlib import Path
from statistics import fmean
from zoneinfo import ZoneInfo

from analytics.simlab_nba import build_nba_count_inputs
from analytics.simlab_nba_market import no_vig_evidence
from analytics.simlab_nba_validation import (
    _poisson_probabilities,
    paired_matchup_forecast,
    paired_minutes_probabilities,
    paired_usage_probabilities,
)
from scripts.score_simlab_nba import load_observations, load_targets, read_capture

MODELS = {
    "simlab_minutes_forecasts_v1": ("paired_poisson", "minutes_adjusted"),
    "simlab_usage_forecasts_v1": ("paired_minutes", "usage_adjusted"),
    "simlab_half_minutes_forecasts_v1": ("paired_poisson", "half_minutes_adjusted"),
    "simlab_matchup_forecasts_v1": ("paired_poisson", "matchup_adjusted"),
    "simlab_extended_matchup_forecasts_v1": ("paired_poisson", "extended_matchup_adjusted"),
    "simlab_market_forecasts_v1": ("market_no_vig", "poisson_recent"),
}
COMPARISONS = ("minutes", "usage", "half_minutes", "matchup", "extended_matchup", "market")
OUTCOMES = {"over", "under", "push"}
HALF_MINUTES_WEIGHT = 0.5


def summarize_deltas(paired: dict) -> list[dict]:
    summaries = []
    for market, games in sorted(paired.items()):
        rows = [row for game in games.values() for row in game]
        summaries.append({
            "market": market, "samples": len(rows), "games": len(games),
            "brier_delta": fmean(row[0] for row in rows),
            "log_loss_delta": fmean(row[1] for row in rows),
            "game_weighted_brier_delta": fmean(fmean(row[0] for row in game) for game in games.values()),
            "game_weighted_log_loss_delta": fmean(fmean(row[1] for row in game) for game in games.values()),
        })
    return summaries


def freeze(
    offers: dict, history: list[dict], now: datetime, *, comparison: str = "minutes",
    market_quotes: list[dict] | None = None,
) -> dict:
    if now.utcoffset() is None:
        raise ValueError("Freeze time must be timezone-aware.")
    if comparison not in COMPARISONS:
        raise ValueError(f"Choose a supported comparison: {', '.join(COMPARISONS)}.")
    usage = comparison == "usage"
    half_minutes = comparison == "half_minutes"
    matchup = comparison in {"matchup", "extended_matchup"}
    extended = comparison == "extended_matchup"
    by_player = defaultdict(list)
    for row in load_observations(history):
        by_player[row.player_id, row.market].append(row)
    seen = set()
    records = []
    excluded = Counter()
    market_quote_exclusions = defaultdict(Counter)
    for target, offer in zip(load_targets(offers), offers["records"], strict=True):
        if usage and target.market != "points":
            excluded["unsupported_usage_market"] += 1
            continue
        if half_minutes and target.market not in {"assists", "rebounds"}:
            excluded["unsupported_half_minutes_market"] += 1
            continue
        if (target.forecast_at.utcoffset() is None or target.game_start.utcoffset() is None
                or not target.forecast_at <= now < target.game_start):
            excluded["not_pregame"] += 1
            continue
        if matchup and not target.opponent:
            excluded["missing_pregame_opponent"] += 1
            continue
        key = (target.player_id, target.game_id, target.market)
        if key in seen:
            excluded["duplicate_player_game_market"] += 1
            continue
        seen.add(key)
        prior = [row for row in by_player[target.player_id, target.market] if row.game_id != target.game_id]
        try:
            models, evidence = build_nba_count_inputs(
                prior, player_id=target.player_id, market=target.market, forecast_at=target.forecast_at,
                line=target.line, seed=0, extended_matchup=extended,
            )
        except ValueError:
            excluded["invalid_target_or_thin_history"] += 1
            continue
        if comparison == "market":
            market, reason = no_vig_evidence(offer, market_quotes or [], now)
            if market is None:
                excluded[reason] += 1
                market_quote_exclusions[target.market][reason] += 1
                continue
            over = market["over_probability"] / 100.0
            probabilities = {
                "market_no_vig": {"over": over, "under": 1.0 - over, "push": 0.0},
                "poisson_recent": _poisson_probabilities(models["poisson"].parameters[0], target.line),
            }
            feature_evidence = {"game_ids": evidence["game_ids"], "samples": evidence["samples"], "market_quote": market}
        elif matchup:
            probabilities, feature_evidence = paired_matchup_forecast(
                models, evidence, target.line, target.opponent, extended=extended,
            )
            if not probabilities:
                excluded["thin_verified_opponent_history"] += 1
                continue
        else:
            probability_builder = paired_usage_probabilities if usage else paired_minutes_probabilities
            probabilities = probability_builder(models, evidence, target.line)
            if not probabilities:
                excluded["thin_usage_history" if usage else "thin_minutes_history"] += 1
                continue
            feature_evidence = evidence["usage_model" if usage else "minutes_model"]
        if half_minutes:
            baseline_mean = feature_evidence["unadjusted_mean"]
            full_mean = models["minutes_adjusted"].parameters[0]
            shrunk_mean = baseline_mean + HALF_MINUTES_WEIGHT * (full_mean - baseline_mean)
            probabilities = {"paired_poisson": probabilities["paired_poisson"],
                             "half_minutes_adjusted": _poisson_probabilities(shrunk_mean, target.line)}
            feature_evidence = feature_evidence | {
                "adjustment_weight": HALF_MINUTES_WEIGHT, "full_minutes_mean": full_mean,
                "projected_mean": shrunk_mean,
            }
        records.append({
            "snapshot_id": target.snapshot_id, "player_id": target.player_id, "game_id": target.game_id,
            "market": target.market, "line": target.line, "game_start": target.game_start.isoformat(),
            "forecast_at": target.forecast_at.isoformat(), "evidence": feature_evidence,
            "probabilities": probabilities,
        })
    return {"schema_version": 1, "research_only": True, "kind": f"simlab_{comparison}_forecasts_v1",
            "frozen_at": now.isoformat(), "records": records, "excluded": dict(excluded),
            **({"market_quote_exclusions": {market: dict(reasons) for market, reasons in market_quote_exclusions.items()}}
               if comparison == "market" else {})}


def score(artifact: dict, finals: list[dict]) -> dict:
    return score_cohorts([artifact], finals)


def score_cohorts(artifacts: list[dict], finals: list[dict]) -> dict:
    if not artifacts or len({item.get("kind") for item in artifacts}) != 1:
        raise ValueError("Score one or more frozen cohorts of the same comparison.")
    kind = artifacts[0].get("kind")
    expected_models = MODELS.get(kind)
    if expected_models is None:
        raise ValueError("Expected a frozen SimLab paired forecast artifact.")
    baseline, challenger = expected_models
    frozen_rows = ((row, datetime.fromisoformat(artifact["frozen_at"]))
                   for artifact in artifacts for row in artifact["records"])
    observations = defaultdict(set)
    for row in load_observations(finals):
        if (row.game_start.utcoffset() is not None and row.available_at.utcoffset() is not None
                and row.available_at > row.game_start and type(row.value) is int and 0 <= row.value <= 100):
            observations[row.player_id, row.game_id, row.market, row.game_start].add(row.value)
    final_game_ids = {key[1] for key in observations}
    scored = defaultdict(list)
    paired = defaultdict(lambda: defaultdict(list))
    games = Counter()
    scored_games = Counter()
    details = []
    missing = []
    seen = set()
    slate_days = set()
    scored_slate_days = set()
    eastern = ZoneInfo("America/New_York")
    for row, frozen_at in frozen_rows:
        start = datetime.fromisoformat(row["game_start"])
        forecast = datetime.fromisoformat(row["forecast_at"])
        if (any(value.utcoffset() is None for value in (start, forecast, frozen_at))
                or not forecast <= frozen_at < start):
            raise ValueError("Forecast artifact was not frozen before tipoff.")
        key = (row["player_id"], row["game_id"], row["market"], start)
        if key[:3] in seen or not isfinite(row["line"]) or row["line"] < 0:
            raise ValueError("Duplicate forecast or invalid line in artifact.")
        seen.add(key[:3])
        slate_day = start.astimezone(eastern).date().isoformat()
        slate_days.add(slate_day)
        games[row["game_id"]] += 1
        probabilities = row["probabilities"]
        if set(probabilities) != set(expected_models) or any(
            set(p) != OUTCOMES or not all(0 <= value <= 1 for value in p.values())
            or not isclose(sum(p.values()), 1.0, abs_tol=1e-9) for p in probabilities.values()
        ):
            raise ValueError("Invalid saved probability distribution.")
        actuals = observations[key]
        if len(actuals) != 1:
            missing.append(row["snapshot_id"])
            continue
        actual = next(iter(actuals))
        outcome = "over" if actual > row["line"] else "under" if actual < row["line"] else "push"
        details.append(row | {"actual": actual, "outcome": outcome})
        scored_slate_days.add(slate_day)
        scored_games[row["game_id"]] += 1
        losses = {}
        for model, p in probabilities.items():
            losses[model] = (
                sum((value - (label == outcome)) ** 2 for label, value in p.items()),
                -log(max(p[outcome], 1e-15)),
            )
            scored[row["market"], model].append(losses[model])
        paired[row["market"]][row["game_id"]].append(tuple(
            left - right for left, right in zip(losses[challenger], losses[baseline], strict=True)
        ))
    return {"schema_version": 1, "research_only": True, "forecast_results": details,
            "forecast_kind": kind, "baseline": baseline, "challenger": challenger,
            "slate_dates": sorted(slate_days), "scored_slate_dates": sorted(scored_slate_days),
            "paired_deltas": summarize_deltas(paired),
            "game_progress": [
                {"game_id": game_id, "offers": count, "scored": scored_games[game_id],
                 "has_final_evidence": game_id in final_game_ids}
                for game_id, count in sorted(games.items())
            ],
            "missing_or_conflicting_final_snapshot_ids": missing,
            "scores": [{"market": market, "model": model, "samples": len(rows),
                        "brier": fmean(brier for brier, _ in rows),
                        "log_loss": fmean(loss for _, loss in rows)}
                       for (market, model), rows in sorted(scored.items())]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("freeze", "score"))
    parser.add_argument("--input", type=Path, action="append", required=True)
    parser.add_argument("--evidence", type=Path, action="append", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--comparison", choices=COMPARISONS,
                        help="Comparison to freeze; defaults to minutes.")
    parser.add_argument("--market-quotes", type=Path, help="Saved sportsbook event capture for the market comparison.")
    args = parser.parse_args()
    try:
        inputs = [read_capture(path) for path in args.input]
        evidence = [read_capture(path) for path in args.evidence]
        records = [row for capture, _ in evidence for row in capture["records"]]
        if args.mode == "score" and args.comparison:
            raise ValueError("Scoring uses the comparison saved in the forecast artifact.")
        if args.mode == "freeze" and len(inputs) != 1:
            raise ValueError("Freeze one matched offer batch at a time.")
        if bool(args.market_quotes) != (args.mode == "freeze" and args.comparison == "market"):
            raise ValueError("--market-quotes is required and only used when freezing the market comparison.")
        quotes, quotes_hash = read_capture(args.market_quotes) if args.market_quotes else ({}, "")
        report = (freeze(inputs[0][0], records, datetime.now(UTC), comparison=args.comparison or "minutes",
                         market_quotes=quotes.get("records"))
                  if args.mode == "freeze" else score_cohorts([item for item, _ in inputs], records))
        if args.mode == "freeze" and not report["records"]:
            breakdown = report.get("market_quote_exclusions")
            extra = f" Quote exclusions by stat: {breakdown}." if breakdown else ""
            raise ValueError(f"No eligible pregame forecasts: {report['excluded']}.{extra}")
        hashes = [digest for _, digest in inputs]
        report["input_sha256"] = {"input": hashes[0] if len(hashes) == 1 else hashes,
                                  "evidence": [value for _, value in evidence]}
        if quotes_hash:
            report["input_sha256"]["market_quotes"] = quotes_hash
        with args.output.open("x", encoding="utf-8") as output:
            json.dump(report, output, indent=2, allow_nan=False)
            output.write("\n")
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        parser.exit(1, f"SimLab prospective validation did not finish: {exc}\n")
    print(f"Wrote {args.output}")


if __name__ == "__main__":
    main()
