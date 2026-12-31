from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from analytics.simlab_nba import NBAObservation
from analytics.simlab_nba_validation import NBATarget, evaluate_nba_baselines


def test_walk_forward_excludes_late_history_and_scores_push():
    start = datetime(2026, 12, 3, 20, tzinfo=UTC)
    target = NBATarget("p", "target", "points", start - timedelta(hours=1), start, 12.0)
    final = NBAObservation("target", "p", "points", start, start + timedelta(hours=3), 12, True)
    prior = [
        NBAObservation(str(i), "p", "points", start - timedelta(days=i),
                       start - timedelta(days=i, hours=-3), 12, True)
        for i in range(1, 6)
    ]
    late = replace(prior[0], game_id="late", available_at=start, value=99)
    report = evaluate_nba_baselines(prior + [final, late], [target, replace(target, snapshot_id="alternate")])
    assert report["excluded"] == {"duplicate_player_game_market": 1}
    assert report["coverage"] == [{"market": "points", "players": 1, "games": 1, "outcomes": {"push": 1}}]
    assert report["excluded_forecasts"] == [dict(snapshot_id="alternate", player_id="p",
                                                 game_id="target", market="points",
                                                 reason="duplicate_player_game_market")]
    assert report["scores"][0] == {
        "market": "points", "model": "empirical", "samples": 1, "brier": 0, "log_loss": 0,
    }
    assert report["scores"][1]["brier"] > 0
    assert not report["minutes_comparison_scores"]
    with_minutes = [replace(row, minutes=20) for row in prior]
    paired = evaluate_nba_baselines(with_minutes + [final], [target])
    assert paired["scores"] == report["scores"]
    assert {row["model"]: row["samples"] for row in paired["minutes_comparison_scores"]} == {
        "paired_poisson": 1, "minutes_adjusted": 1,
    }
    assert paired["forecast_results"][0]["minutes_comparison"]["paired_games"] == 5
    challenger = evaluate_nba_baselines(prior + [final], [target], include_smoothed=True)
    probabilities = challenger["forecast_results"][0]["probabilities"]["smoothed_empirical"]
    assert sum(probabilities.values()) == pytest.approx(1.0)
    assert all(0 < p < 1 for p in probabilities.values())
    assert challenger["scores"][:2] == report["scores"]
    assert evaluate_nba_baselines(prior[:4] + [final, late], [target])["excluded"] == {"thin_prior_history": 1}


def test_conflicting_target_finals_are_not_scored():
    start = datetime(2026, 12, 3, 20, tzinfo=UTC)
    target = NBATarget("p", "target", "points", start - timedelta(hours=1), start, 12.0)
    final = NBAObservation("target", "p", "points", start, start + timedelta(hours=3), 12, True)
    report = evaluate_nba_baselines([final, replace(final, value=14)], [target])
    assert report["excluded"] == {"missing_or_conflicting_final": 1}
    assert report["excluded_forecasts"][0]["reason"] == "missing_or_conflicting_final"
    assert not report["scores"]
    assert not report["coverage"]


def test_usage_comparison_uses_only_same_supported_prior_games():
    start = datetime(2026, 12, 8, tzinfo=UTC)
    cutoff = start - timedelta(hours=1)
    target = NBATarget("p", "target", "points", cutoff, start, 19.5)
    history = [
        NBAObservation(str(i), "p", "points", start - timedelta(days=i),
                       start - timedelta(days=i, hours=-3), 20, True, 30, 30 if i < 6 else 10)
        for i in range(1, 7)
    ]
    final = NBAObservation("target", "p", "points", start, start + timedelta(hours=3), 25, True)
    late = replace(history[0], usage_pct=99, available_at=cutoff)
    extra = replace(history[0], game_id="no-usage", value=80, usage_pct=None)
    report = evaluate_nba_baselines(history + [final, late, extra], [target])
    comparison = report["forecast_results"][0]["usage_comparison"]
    assert comparison["game_ids"] == ["1", "2", "3", "4", "5", "6"]
    assert comparison["paired_minutes_mean"] == 20
    assert comparison["probabilities"]["usage_adjusted"]["over"] > comparison["probabilities"]["paired_minutes"]["over"]
    assert {row["model"]: row["samples"] for row in report["usage_comparison_scores"]} == {
        "paired_minutes": 1, "usage_adjusted": 1,
    }
    conflicts = [replace(row, usage_pct=60) for row in history[:2]]
    assert not evaluate_nba_baselines(history + conflicts + [final], [target])["usage_comparison_scores"]


def test_game_weighted_scores_do_not_overweight_games_with_more_offers():
    start = datetime(2026, 12, 3, 20, tzinfo=UTC)
    targets = [
        NBATarget(player, game, "points", start - timedelta(hours=1), start, 12.5)
        for player, game in (("a", "game-1"), ("b", "game-1"), ("c", "game-2"))
    ]
    history = [
        NBAObservation(str(i), target.player_id, "points", start - timedelta(days=i),
                       start - timedelta(days=i, hours=-3), 12, True)
        for target in targets for i in range(1, 6)
    ]
    finals = [
        NBAObservation(target.game_id, target.player_id, "points", start,
                       start + timedelta(hours=3), 12 if target.game_id == "game-1" else 13, True)
        for target in targets
    ]
    report = evaluate_nba_baselines(history + finals, targets)
    assert report["scores"][0]["brier"] == pytest.approx(2 / 3)
    assert report["game_weighted_scores"][0]["games"] == 2
    assert report["game_weighted_scores"][0]["brier"] == pytest.approx(1.0)
