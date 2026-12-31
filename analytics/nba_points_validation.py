"""Chronological, read-only validation of locked NBA points forecasts."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import UTC, datetime
from math import isfinite, sqrt
from zoneinfo import ZoneInfo

from analytics.chronological_interval import evaluate_chronological_interval
from analytics.nba_points_minutes import MODEL_VERSION as MINUTES_SHADOW_VERSION
from analytics.nba_points_shot_volume import MODEL_VERSION as SHOT_VOLUME_SHADOW_VERSION
from analytics.observed_stat_range import locked_observed_range, observed_range_audit
from analytics.paired_error_evidence import paired_error_evidence
from analytics.wilson_interval import wilson_interval_95
from services.game_team_features import NBA_DEFENSE_CONTEXT_VERSION
from utils.entity_normalization import canonical_person_key

VERIFIED_FINAL_SOURCES = {"espn", "nba_api", "statshawk", "balldontlie"}
NBA_GAME_TIMEZONE = ZoneInfo("America/New_York")


def _time(value: object) -> datetime | None:
    if isinstance(value, datetime):
        stamp = value
    else:
        try:
            stamp = datetime.fromisoformat(str(value or "").replace("Z", "+00:00"))
        except (TypeError, ValueError):
            return None
    return stamp.replace(tzinfo=UTC) if stamp.tzinfo is None else stamp.astimezone(UTC)


def _number(value: object) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if isfinite(result) else None


def _game_date(value: object) -> str | None:
    stamp = _time(value)
    return stamp.astimezone(NBA_GAME_TIMEZONE).date().isoformat() if stamp else None


def _eligible(row: dict) -> str | None:
    if row.get("legacy_quarantined"):
        return "quarantined"
    if str(row.get("sport") or "").upper() != "NBA" or str(row.get("stat") or "").upper() not in {"POINTS", "PTS"}:
        return "other_market"
    if row.get("evidence_origin") == "prospective_board":
        player = str(row.get("player") or "").strip()
        team = str(row.get("team") or "").strip().upper()
        game_teams = [part.strip().upper() for part in str(row.get("game") or "").split("@")]
        if " + " in player or (team and len(game_teams) == 2 and team not in game_teams):
            return "invalid_individual_board_identity"
    if row.get("outcome_source") not in VERIFIED_FINAL_SOURCES or row.get("result") not in {"Win", "Loss"}:
        return "unverified_final"
    snapshot = row.get("feature_snapshot") or {}
    if isinstance(snapshot, dict) and snapshot.get("source") == "market_prior":
        return "market_prior_only"
    if not isinstance(snapshot, dict) or snapshot.get("source") != "verified_history_distribution":
        return "no_locked_points_forecast"
    if not row.get("independent_market_key") or not row.get("model_version") or "legacy" in str(row["model_version"]).lower():
        return "missing_identity_or_version"
    if not row.get("player_identity_id") and not canonical_person_key(row.get("player")):
        return "missing_player_identity"
    feature_at, predicted, game, settled = (_time(row.get(key)) for key in (
        "feature_as_of", "predicted_at", "game_time", "settled_at",
    ))
    if not all((feature_at, predicted, game, settled)):
        return "not_locked_before_game"
    if feature_at > predicted:
        gap_seconds = (feature_at - predicted).total_seconds()
        if 3 * 3600 <= gap_seconds <= 6 * 3600 and feature_at < game <= settled:
            return "suspected_timestamp_timezone_mismatch"
        return "not_locked_before_game"
    if not predicted < game <= settled:
        return "not_locked_before_game"
    features = snapshot.get("features") or {}
    if not isinstance(features, dict):
        return "no_locked_points_forecast"
    provenance = features.get("nba_points_history_provenance")
    if isinstance(provenance, dict):
        if provenance.get("status") == "imported_after_lock" or (_number(provenance.get("imported_after_lock")) or 0) > 0:
            return "history_imported_after_lock"
        if provenance.get("status") == "invalid_import_time" or (_number(provenance.get("invalid_import_time")) or 0) > 0:
            return "invalid_history_import_time"
    season_end = str(features.get("season_end") or "")[:10]
    game_day = _game_date(game)
    if not game_day:
        return "not_locked_before_game"
    if season_end and season_end >= game_day:
        return "postgame_history"
    actual, line, projection, probability = (_number(row.get(key)) for key in (
        "actual", "line", "projection", "probability",
    ))
    if any(value is None for value in (actual, line, projection, probability)) or not 0 <= probability <= 100:
        return "invalid_number"
    if actual == line or row.get("direction") not in {"Over", "Under"}:
        return "push_or_direction"
    expected = "Win" if (actual > line) == (row["direction"] == "Over") else "Loss"
    if row["result"] != expected:
        return "conflicting_result"
    return None


def _metrics(rows: list[dict]) -> dict:
    if not rows:
        return {"samples": 0, "mae": None, "rmse": None, "brier": None, "calibration_gap_points": None}
    errors = [row["projection"] - row["actual"] for row in rows]
    brier = [((row["probability"] / 100) - (row["result"] == "Win")) ** 2 for row in rows]
    predicted_rate = sum(row["probability"] for row in rows) / len(rows)
    actual_rate = 100 * sum(row["result"] == "Win" for row in rows) / len(rows)
    return {
        "samples": len(rows),
        "mae": round(sum(abs(error) for error in errors) / len(errors), 3),
        "rmse": round(sqrt(sum(error * error for error in errors) / len(errors)), 3),
        "brier": round(sum(brier) / len(brier), 4),
        "predicted_hit_rate": round(predicted_rate, 1),
        "actual_hit_rate": round(actual_rate, 1),
        "calibration_gap_points": round(actual_rate - predicted_rate, 1),
    }


def _confidence_buckets(rows: list[dict]) -> list[dict]:
    buckets = []
    for low in range(0, 100, 10):
        segment = [
            row for row in rows
            if low <= row["probability"] < low + 10 or low == 90 and row["probability"] == 100
        ]
        if not segment:
            continue
        wins = sum(row["result"] == "Win" for row in segment)
        buckets.append({
            "label": f"{low}-{low + 10}%",
            "wins": wins,
            "actual_hit_interval_95": wilson_interval_95(wins, len(segment)),
            **_metrics(segment),
        })
    return buckets


def _baseline(rows: list[dict], key: str) -> dict:
    pairs = [(row["actual"], _number(row[key])) for row in rows]
    errors = [prediction - actual for actual, prediction in pairs if prediction is not None]
    return {
        "samples": len(errors),
        "mae": round(sum(abs(error) for error in errors) / len(errors), 3) if errors else None,
        "rmse": round(sqrt(sum(error * error for error in errors) / len(errors)), 3) if errors else None,
    }


def _locked_minutes_projection(features: dict) -> float | None:
    shadow = features.get("nba_points_minutes_shadow")
    if not isinstance(shadow, dict) or shadow.get("model_version") != MINUTES_SHADOW_VERSION:
        return None
    if shadow.get("shadow_only") is not True or shadow.get("status") not in {"awaiting_holdout", "shadow_evaluation"}:
        return None
    sample = _number(shadow.get("sample_size"))
    projection = _number(shadow.get("expected_points"))
    if sample is None or sample < 5 or projection is None or not 0 <= projection <= 100:
        return None
    return projection


def _locked_shot_volume_projection(features: dict) -> float | None:
    shadow = features.get("nba_points_shot_volume_shadow")
    if not isinstance(shadow, dict) or shadow.get("model_version") != SHOT_VOLUME_SHADOW_VERSION:
        return None
    if shadow.get("shadow_only") is not True or shadow.get("status") not in {"awaiting_holdout", "shadow_evaluation"}:
        return None
    sample = _number(shadow.get("sample_size"))
    projection = _number(shadow.get("expected_points"))
    if sample is None or sample < 5 or projection is None or not 0 <= projection <= 100:
        return None
    return projection


def _locked_defense_score(features: dict, row: dict) -> float | None:
    context = features.get("nba_points_opponent_defense")
    if not isinstance(context, dict) or context.get("model_version") != NBA_DEFENSE_CONTEXT_VERSION:
        return None
    if context.get("shadow_only") is not True:
        return None
    captured = _time(context.get("evidence_as_of"))
    predicted = _time(row.get("predicted_at"))
    game = _time(row.get("game_time"))
    score = _number(context.get("advantage_score"))
    sample = _number(context.get("opponent_sample_size"))
    teams = _number(context.get("ranked_teams"))
    if (not all((captured, predicted, game)) or not captured <= predicted < game
            or score is None or not 0 <= score <= 100
            or sample is None or sample < 5 or teams is None or teams < 10):
        return None
    return score


def _chronological_board_holdout(rows: list[dict]) -> dict:
    total_board_samples = len(rows)
    rows = [row for row in rows if row["history_provenance_status"] == "verified"]
    excluded_unverified_history_timing = total_board_samples - len(rows)
    dates = sorted({row["game_date"] for row in rows})
    if len(rows) < 30 or len(dates) < 5:
        return {
            "status": "insufficient_board_evidence",
            "board_samples": len(rows), "game_dates": len(dates),
            "excluded_unverified_history_timing": excluded_unverified_history_timing,
            "reason": "At least 30 settled board offers with verified pregame history timing across five game dates are needed for a later-games check.",
        }
    cutoff = dates[int(len(dates) * 0.7)]
    later = [row for row in rows if row["game_date"] >= cutoff]
    if len(later) < 10:
        return {
            "status": "insufficient_later_games",
            "board_samples": len(rows), "game_dates": len(dates),
            "excluded_unverified_history_timing": excluded_unverified_history_timing,
            "later_samples": len(later), "cutoff_game_date": cutoff,
            "reason": "Fewer than ten independent offers settled in the later-game window.",
        }
    paired_minutes = [row for row in later if row["minutes_shadow_projection"] is not None]
    paired_shot_volume = [row for row in later if row["shot_volume_shadow_projection"] is not None]
    forecast_metrics = _metrics(later)
    first_holdout_prediction = min(_time(row["predicted_at"]) for row in later)
    earlier = [
        row for row in rows
        if row["game_date"] < cutoff and _time(row["settled_at"]) < first_holdout_prediction
    ]
    # Fit the constant-rate benchmark only on the earlier dates.
    prior_rate = sum(row["result"] == "Win" for row in earlier) / len(earlier) if earlier else None
    prior_brier = (
        round(sum((prior_rate - (row["result"] == "Win")) ** 2 for row in later) / len(later), 4)
        if prior_rate is not None else None
    )
    line_metrics = _baseline(later, "line")
    mae_difference = round(forecast_metrics["mae"] - line_metrics["mae"], 3)
    shadow_uncertainty = {}
    for name, candidate, eligible in (
        ("minutes", "minutes_shadow_projection", paired_minutes),
        ("shot_volume", "shot_volume_shadow_projection", paired_shot_volume),
    ):
        common = [row for row in eligible if row.get("recent_5_mean") is not None]
        shadow_uncertainty[name] = {
            baseline: paired_error_evidence(common, candidate, baseline)
            for baseline in ("projection", "recent_5_mean", "line")
        }


    return {
        "status": "exploratory_holdout",
        "board_samples": len(rows), "game_dates": len(dates),
        "excluded_unverified_history_timing": excluded_unverified_history_timing,
        "cutoff_game_date": cutoff,
        "earlier_samples": len(rows) - len(later),
        "later_samples": len(later),
        "forecast": forecast_metrics,
        "probability_benchmarks": {
            "samples": len(later),
            "forecast_brier": forecast_metrics["brier"],
            "coin_flip_brier": 0.25,
            "earlier_sample_count": len(earlier),
            "earlier_hit_rate": round(prior_rate * 100, 1) if prior_rate is not None else None,
            "earlier_hit_rate_brier": prior_brier,
            "skill_vs_earlier_hit_rate": (
                round(1 - forecast_metrics["brier"] / prior_brier, 4)
                if prior_brier and forecast_metrics["brier"] is not None else None
            ),
        },
        "forecast_vs_exact_line": {
            "status": "line_lower_error" if mae_difference > 0 else "forecast_lower_error" if mae_difference < 0 else "equal_error",
            "mae_difference_points": mae_difference,
            "note": "Same later-game offers. Projection error only; the line is not a market win probability.",
        },
        "forecast_vs_exact_line_uncertainty": paired_error_evidence(later, "projection", "line"),
        "matchup_shadow_vs_base": paired_error_evidence(later, "matchup_shadow_projection", "projection"),
        "later_game_calibration_buckets": _confidence_buckets(later),
        "observed_range_audit": observed_range_audit(later),
        "exact_line": line_metrics,
        "locked_recent_5_mean": _baseline(later, "recent_5_mean"),
        "paired_minutes": {
            "samples": len(paired_minutes),
            "champion": _baseline(paired_minutes, "projection"),
            "minutes_shadow": _baseline(paired_minutes, "minutes_shadow_projection"),
            "exact_line": _baseline(paired_minutes, "line"),
        },
        "paired_shot_volume": {
            "samples": len(paired_shot_volume),
            "champion": _baseline(paired_shot_volume, "projection"),
            "shot_volume_shadow": _baseline(paired_shot_volume, "shot_volume_shadow_projection"),
            "exact_line": _baseline(paired_shot_volume, "line"),
        },
        "shadow_uncertainty": shadow_uncertainty,
        "promotion_ready": False,
        "reason": "Later-game board evidence is descriptive; neither challenger has a validated exact-line probability.",
    }


def nba_points_release_gate(versions: list[dict]) -> dict:
    """Keep NBA Points challengers in research until paired later-game evidence is decisive."""
    candidates = [row for row in versions if "opportunity-aware-distribution" in row.get("model_version", "")]
    if not candidates:
        return {"status": "research_only", "model_version": None,
                "blockers": ["No settled opportunity-aware NBA Points board cohort is available."]}
    candidate = max(candidates, key=lambda row: row.get("last_game") or "")
    holdout = candidate.get("chronological_board_holdout") or {}
    blockers = []
    later_samples = holdout.get("later_samples", 0)
    if holdout.get("status") != "exploratory_holdout" or holdout.get("later_samples", 0) < 30:
        blockers.append(f"At least 30 import-verified later-game board outcomes are needed ({later_samples}/30).")
    comparisons = holdout.get("shadow_uncertainty") or {}
    if not any(
        all(
            (interval := (comparison.get(baseline) or {}).get("date_block_interval_95"))
            and (interval[0] or 0) > 0
            for baseline in ("line", "projection", "recent_5_mean")
        )
        for comparison in comparisons.values()
    ):
        blockers.append("No challenger has demonstrated lower points error than the current forecast, exact line, and recent-five average on the same later-game offers.")
    blockers.append("Challenger exact-line probabilities have not been calibrated and validated on later games.")
    blockers.append("Exact provider payout evidence is not available for a verified EV claim.")
    return {"status": "research_only", "model_version": candidate["model_version"],
            "later_samples": later_samples, "blockers": blockers}


def evaluate_nba_points_predictions(rows: list[dict]) -> dict:
    """Use only independently settled offers whose pregame evidence is locked."""
    excluded: Counter[str] = Counter()
    excluded_by_origin: dict[str, Counter[str]] = defaultdict(Counter)
    observed_by_origin: Counter[str] = Counter()
    selected: dict[tuple[str, str, str], dict] = {}
    origin_selected: dict[tuple[str, str, str, str], dict] = {}
    for row in sorted(rows, key=lambda item: _time(item.get("predicted_at")) or datetime.max.replace(tzinfo=UTC)):
        row_origin = str(row.get("evidence_origin") or "placed_entry")
        observed_by_origin[row_origin] += 1
        reason = _eligible(row)
        if reason:
            excluded[reason] += 1
            excluded_by_origin[row_origin][reason] += 1
            continue
        normalized_player = canonical_person_key(row.get("player"))
        player_key = f"name:{normalized_player}" if normalized_player else f"id:{row['player_identity_id']}"
        game_date = _game_date(row["game_time"]) or ""
        key = (str(row["model_version"]), player_key, game_date)
        origin = str(row.get("evidence_origin") or "placed_entry")
        origin_key = (key[0], origin, player_key, game_date)
        snapshot = row["feature_snapshot"]
        features = snapshot.get("features") or {}
        provenance = features.get("nba_points_history_provenance")
        matchup_shadow = features.get("matchup_projection_shadow") or {}
        matchup_projection = (
            _number(matchup_shadow.get("adjusted_projection"))
            if isinstance(matchup_shadow, dict)
            and matchup_shadow.get("model_version") == "head-to-head-shrinkage-shadow-v1"
            and matchup_shadow.get("applied_to_projection") is False
            and _number(matchup_shadow.get("base_projection")) == float(row["projection"])
            else None
        )
        evaluated = {
            **row,
            "actual": float(row["actual"]),
            "line": float(row["line"]),
            "projection": float(row["projection"]),
            "probability": float(row["probability"]),
            "recent_5_mean": _number(features.get("recent_5_mean")),
            "minutes_shadow_projection": _locked_minutes_projection(features),
            "shot_volume_shadow_projection": _locked_shot_volume_projection(features),
            "matchup_shadow_projection": matchup_projection,
            "matchup_indicator": _locked_defense_score(features, row),
            "observed_range": locked_observed_range(snapshot),
            "verified_games": _number(features.get("verified_games")),
            "history_provenance_status": str(provenance.get("status") or "timestamp_unverified")
            if isinstance(provenance, dict) else "legacy_unrecorded",
            "game_date": game_date,
            "evidence_origin": origin,
        }
        origin_selected.setdefault(origin_key, evaluated)
        if key in selected:
            excluded["duplicate_player_game"] += 1
            excluded_by_origin[row_origin]["duplicate_player_game"] += 1
            continue
        selected[key] = evaluated
    grouped: dict[str, list[dict]] = defaultdict(list)
    for row in selected.values():
        grouped[row["model_version"]].append(row)
    versions = []
    for version, version_rows in sorted(grouped.items()):
        version_rows.sort(key=lambda item: (item["game_date"], str(item["independent_market_key"])))
        verified_rows = [row for row in version_rows if row["history_provenance_status"] == "verified"]
        buckets = _confidence_buckets(version_rows)
        thresholds = []
        for label, low, high in (("Under 15", 0, 15), ("15-24.5", 15, 25), ("25-34.5", 25, 35), ("35+", 35, float("inf"))):
            segment = [row for row in version_rows if low <= row["line"] < high]
            if segment:
                thresholds.append({"label": label, **_metrics(segment)})
        history_segments = []
        for label, low, high in (("Under 10", 0, 10), ("10-19", 10, 20), ("20+", 20, float("inf"))):
            segment = [row for row in version_rows if row["verified_games"] is not None and low <= row["verified_games"] < high]
            if segment:
                history_segments.append({"label": label, **_metrics(segment)})
        origin_metrics = {
            origin: {
                "metrics": _metrics(origin_rows),
                "verified_pregame_metrics": _metrics([
                    row for row in origin_rows if row["history_provenance_status"] == "verified"
                ]),
                "paired_baselines": {
                    "exact_line": _baseline(origin_rows, "line"),
                    "locked_recent_5_mean": _baseline(origin_rows, "recent_5_mean"),
                    "locked_minutes_shadow": _baseline(origin_rows, "minutes_shadow_projection"),
                    "locked_shot_volume_shadow": _baseline(origin_rows, "shot_volume_shadow_projection"),
                },
            }
            for origin in sorted({key[1] for key in origin_selected if key[0] == version})
            if (origin_rows := [row for key, row in origin_selected.items() if key[0] == version and key[1] == origin])
        }
        calibration_by_origin = {}
        for origin in sorted({key[1] for key in origin_selected if key[0] == version}):
            cohort = [
                row for key, row in origin_selected.items()
                if key[0] == version and key[1] == origin
            ]
            verified = [row for row in cohort if row["history_provenance_status"] == "verified"]
            calibration_by_origin[origin] = {
                "status": "descriptive_only" if verified else "no_import_verified_outcomes",
                "samples": len(verified),
                "excluded_unverified_history_timing": len(cohort) - len(verified),
                "buckets": _confidence_buckets(verified),
                "note": "Observed settled outcomes by forecast confidence. Board and placed-entry cohorts stay separate; intervals describe the observed hit rate, not next-game certainty.",
            }
        matchup_rows = [row for row in version_rows if row["matchup_indicator"] is not None]

        def matchup_segments(rows: list[dict]) -> list[dict]:
            segments = []
            for label, low, high in (
                ("Lower points allowed", 0, 100 / 3),
                ("Middle", 100 / 3, 200 / 3),
                ("Higher points allowed", 200 / 3, 100),
            ):
                segment = [row for row in rows if low <= row["matchup_indicator"] < high
                           or high == 100 and row["matchup_indicator"] == 100]
                if segment:
                    segments.append({
                        "label": label, "indicator_range": [round(low, 2), round(high, 2)],
                        **_metrics(segment),
                        "paired_baselines": {
                            "exact_line": _baseline(segment, "line"),
                            "locked_recent_5_mean": _baseline(segment, "recent_5_mean"),
                        },
                    })
            return segments

        prospective_matchup_rows = [
            row for key, row in origin_selected.items()
            if key[0] == version and key[1] == "prospective_board" and row["matchup_indicator"] is not None
        ]
        versions.append({
            "model_version": version,
            "evidence_origin": next(iter(origin_metrics)) if len(origin_metrics) == 1 else "mixed",
            "by_evidence_origin": origin_metrics,
            "chronological_board_holdout": _chronological_board_holdout([
                row for key, row in origin_selected.items() if key[0] == version and key[1] == "prospective_board"
            ]),
            "chronological_interval": evaluate_chronological_interval([
                row for key, row in origin_selected.items() if key[0] == version and key[1] == "prospective_board"
            ], maximum_actual=100),
            "first_game": version_rows[0]["game_date"],
            "last_game": version_rows[-1]["game_date"],
            "metrics": _metrics(version_rows),
            "verified_pregame_metrics": _metrics(verified_rows),
            "verified_pregame_paired_baselines": {
                "exact_line": _baseline(verified_rows, "line"),
                "locked_recent_5_mean": _baseline(verified_rows, "recent_5_mean"),
            },
            "verified_pregame_paired_comparison": {
                "exact_line": paired_error_evidence(verified_rows, "projection", "line"),
                "locked_recent_5_mean": paired_error_evidence(
                    verified_rows, "projection", "recent_5_mean"
                ),
            },
            "observed_range_audit": observed_range_audit(version_rows),
            "paired_baselines": {
                "exact_line": _baseline(version_rows, "line"),
                "locked_recent_5_mean": _baseline(version_rows, "recent_5_mean"),
                "locked_minutes_shadow": _baseline(version_rows, "minutes_shadow_projection"),
                "locked_shot_volume_shadow": _baseline(version_rows, "shot_volume_shadow_projection"),
            },
            "calibration_buckets": buckets,
            "calibration_by_origin": calibration_by_origin,
            "by_line": thresholds,
            "by_history_size": history_segments,
            "history_import_provenance": dict(sorted(Counter(
                row["history_provenance_status"] for row in version_rows
            ).items())),
            "matchup_difficulty": {
                "status": "descriptive_segments" if matchup_rows or prospective_matchup_rows else "unavailable",
                "samples": len(matchup_rows), "segments": matchup_segments(matchup_rows),
                "prospective_board": {
                    "samples": len(prospective_matchup_rows),
                    "segments": matchup_segments(prospective_matchup_rows),
                },
                "reason": (
                    "Locked pregame opponent team points-allowed percentiles. Prospective board outcomes are shown separately from placed-entry selections; neither proves a player matchup effect."
                    if matchup_rows or prospective_matchup_rows else "No versioned, pregame opponent-defense comparison is locked in these records."
                ),
            },
            "promotion_ready": False,
        })
    paired = []
    for version in versions:
        paired_rows = [
            row for row in grouped[version["model_version"]]
            if row["evidence_origin"] == "prospective_board"
            and row["history_provenance_status"] == "verified"
            and (row["minutes_shadow_projection"] is not None or row["shot_volume_shadow_projection"] is not None)
        ]
        if paired_rows:
            minutes_rows = [row for row in paired_rows if row["minutes_shadow_projection"] is not None]
            shot_volume_rows = [row for row in paired_rows if row["shot_volume_shadow_projection"] is not None]
            paired.append({
                "model_version": version["model_version"],
                "samples": len(minutes_rows),
                "champion": _baseline(minutes_rows, "projection"),
                "minutes_shadow": _baseline(minutes_rows, "minutes_shadow_projection"),
                "minutes_vs_champion": paired_error_evidence(
                    minutes_rows, "minutes_shadow_projection", "projection"
                ),
                "recent_5_mean": _baseline(minutes_rows, "recent_5_mean"),
                "exact_line": _baseline(minutes_rows, "line"),
                "shot_volume": {
                    "samples": len(shot_volume_rows),
                    "champion": _baseline(shot_volume_rows, "projection"),
                    "shot_volume_shadow": _baseline(shot_volume_rows, "shot_volume_shadow_projection"),
                    "vs_champion": paired_error_evidence(
                        shot_volume_rows, "shot_volume_shadow_projection", "projection"
                    ),
                    "recent_5_mean": _baseline(shot_volume_rows, "recent_5_mean"),
                    "exact_line": _baseline(shot_volume_rows, "line"),
                },
            })
    independent_player_games = {(key[1], key[2]) for key in selected}
    provenance_verified_games = {
        (key[1], key[2]) for key, row in selected.items()
        if row["history_provenance_status"] == "verified"
    }
    provenance_verified_dates = {game_date for _, game_date in provenance_verified_games}
    origin_counts = {
        origin: len({(key[2], key[3]) for key in origin_selected if key[1] == origin})
        for origin in {key[1] for key in origin_selected}
    }
    return {
        "status": "evidence_available" if versions else "insufficient_locked_evidence",
        "examined": len(rows),
        "eligible_independent": len(independent_player_games),
        "pregame_provenance_verified_independent": len(provenance_verified_games),
        "pregame_provenance_verified_game_dates": len(provenance_verified_dates),
        "evidence_origins": origin_counts,
        "evidence_maturity": (
            "initial_evaluation"
            if len(provenance_verified_games) >= 100 and len(provenance_verified_dates) >= 5
            else "exploratory"
        ),
        "excluded": dict(sorted(excluded.items())),
        "observed_settled_by_origin": dict(sorted(observed_by_origin.items())),
        "excluded_by_origin": {
            origin: dict(sorted(counts.items())) for origin, counts in sorted(excluded_by_origin.items())
        },
        "versions": versions,
        "challenger_comparison": {
            "status": "paired_exploratory" if paired else "not_paired",
            "versions": paired,
            "reason": (
                "Only import-verified prospective board offers enter this paired minutes and shot-volume comparison. "
                "Their estimates can be compared with the current forecast on the same settled offers. "
                "Neither challenger has a calibrated probability, so projection error alone cannot authorize promotion."
                if paired else
                "The NBA points challenger has no paired, locked pregame outcomes yet; it cannot be promoted from this report."
            ),
        },
        "release_gate": nba_points_release_gate(versions),
        "ev": None,
        "note": "Read-only chronological evaluation. The same settled offers are used for model and line baselines; market line is not a no-vig probability.",
    }
