from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from analytics.simlab import simulate
from analytics.simlab_nba import NBAObservation, build_nba_count_inputs


def test_frozen_inputs_exclude_future_unverified_and_conflicting_history():
    cutoff = datetime(2026, 12, 3, tzinfo=UTC)
    rows = [
        NBAObservation(str(i), "player", "rebounds", cutoff - timedelta(days=i + 1),
                       cutoff - timedelta(days=i, hours=12), i, True)
        for i in range(7)
    ]
    contaminated = [
        replace(rows[0], value=80, available_at=cutoff),
        replace(rows[1], value=80, verified=False),
        replace(rows[2], value=80),
        rows[3],
    ]
    models, evidence = build_nba_count_inputs(
        rows + contaminated, player_id="player", market="rebounds", forecast_at=cutoff, line=3, seed=4,
    )
    assert evidence["game_ids"] == ["0", "1", "3", "4", "5", "6"]
    assert evidence["conflicting_games_excluded"] == 1
    assert models["empirical"].parameters == (0, 1, 3, 4, 5, 6)
    report = simulate(models["poisson"])
    assert report["mean"] == pytest.approx(19 / 6, abs=.1)
    assert report["minimum"] >= 0
    assert report["probabilities"]["push"] > 0


def test_thin_history_has_no_fabricated_nba_forecast():
    with pytest.raises(ValueError, match="five verified prior games"):
        build_nba_count_inputs([], player_id="player", market="points",
                               forecast_at=datetime.now(UTC), line=20.5, seed=7)


def test_minutes_challenger_requires_five_consistent_point_in_time_pairs():
    cutoff = datetime(2026, 12, 3, tzinfo=UTC)
    rows = [
        NBAObservation(str(i), "player", "points", cutoff - timedelta(days=i + 1),
                       cutoff - timedelta(days=i, hours=12), 18, True, 20 if i < 5 else 40)
        for i in range(6)
    ]
    late = replace(rows[0], minutes=60, available_at=cutoff)
    args = dict(player_id="player", market="points", forecast_at=cutoff, line=18.5, seed=7)
    models, evidence = build_nba_count_inputs(rows + [late], **args)
    assert evidence["minutes_model"]["expected_minutes"] == 20
    assert models["minutes_adjusted"].parameters == pytest.approx((108 / 140 * 20,))
    conflicts = [replace(row, minutes=45) for row in rows[:2]]
    models, _ = build_nba_count_inputs(rows + conflicts, **args)
    assert "minutes_adjusted" not in models
    assert models["poisson"].parameters == (18,)
