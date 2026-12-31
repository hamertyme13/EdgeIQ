from datetime import UTC, datetime, timedelta

import pytest

from scripts.validate_simlab_minutes import freeze, score, score_cohorts, summarize_deltas


def test_frozen_minutes_forecast_scores_without_refitting():
    start = datetime(2026, 12, 8, tzinfo=UTC)
    offer = {
        "kind": "offer", "espn_player_id": "player", "espn_game_id": "target",
        "snapshot_id": "offer", "market": "points", "line": 17.5,
        "game_start": start.isoformat(), "captured_at": (start - timedelta(hours=2)).isoformat(),
    }
    final = {
        "kind": "final", "source": "espn", "player_id": "player", "game_id": "target",
        "market": "points", "value": 20, "minutes": 35,
        "game_start": start.isoformat(), "available_at": (start + timedelta(hours=3)).isoformat(),
    }
    history = [
        final | {"game_id": str(i), "game_start": (start - timedelta(days=i)).isoformat(),
                 "available_at": (start - timedelta(days=i, hours=-3)).isoformat(),
                 "minutes": 20 + i * 2, "box_score_usage_pct": 15 + i}
        for i in range(1, 7)
    ]
    as_of = start - timedelta(hours=1)
    offers = {"records": [offer, offer]}
    artifact = freeze(offers, history + [final], as_of)
    record, = artifact["records"]
    assert artifact["excluded"] == {"duplicate_player_game_market": 1}
    assert record["evidence"]["game_ids"] == ["1", "2", "3", "4", "5", "6"]
    assert record["probabilities"]["minutes_adjusted"] != record["probabilities"]["paired_poisson"]
    assert freeze(offers, history, start)["excluded"] == {"not_pregame": 2}
    late_history = [row | {"available_at": as_of.isoformat()} for row in history]
    assert not freeze(offers, late_history, as_of)["records"]
    assert score(artifact, [])["missing_or_conflicting_final_snapshot_ids"] == ["offer"]
    assert not score(artifact, [final, final | {"value": 17}])["scores"]
    report = score(artifact, [final])
    assert report["game_progress"] == [
        {"game_id": "target", "offers": 1, "scored": 1, "has_final_evidence": True},
    ]
    delta, = report["paired_deltas"]
    assert delta["samples"] == delta["games"] == 1
    assert delta["brier_delta"] == delta["game_weighted_brier_delta"]
    assert not score(artifact, [])["game_progress"][0]["has_final_evidence"]
    assert report["forecast_results"][0]["probabilities"] == record["probabilities"]
    assert report["forecast_results"][0]["outcome"] == "over"
    with pytest.raises(ValueError, match="before tipoff"):
        score(artifact | {"frozen_at": start.isoformat()}, [final])

    usage = freeze({"records": [offer, offer | {"market": "assists"}]}, history, as_of, comparison="usage")
    assert usage["kind"] == "simlab_usage_forecasts_v1"
    assert usage["excluded"] == {"unsupported_usage_market": 1}
    assert {row["model"] for row in score(usage, [final])["scores"]} == {"paired_minutes", "usage_adjusted"}
    assert not freeze(offers, history[:4], as_of, comparison="usage")["records"]
    with pytest.raises(ValueError, match="Invalid saved"):
        score(usage | {"kind": artifact["kind"]}, [final])

    assists = offer | {"market": "assists"}
    assist_history = [row | {"market": "assists"} for row in history]
    half = freeze({"records": [assists, offer]}, assist_history, as_of, comparison="half_minutes")
    row, = half["records"]
    assert half["excluded"] == {"unsupported_half_minutes_market": 1}
    assert row["evidence"]["adjustment_weight"] == 0.5
    assert row["evidence"]["projected_mean"] == pytest.approx(
        (row["evidence"]["unadjusted_mean"] + row["evidence"]["full_minutes_mean"]) / 2
    )
    full = freeze({"records": [assists]}, assist_history, as_of)
    assert row["probabilities"]["paired_poisson"] == full["records"][0]["probabilities"]["paired_poisson"]
    later = start + timedelta(days=1)
    next_offer = assists | {"espn_game_id": "next", "snapshot_id": "next", "game_start": later.isoformat(),
                            "captured_at": (later - timedelta(hours=2)).isoformat()}
    second = freeze({"records": [next_offer]}, assist_history, later - timedelta(hours=1), comparison="half_minutes")
    first_final = final | {"market": "assists"}
    second_final = first_final | {"game_id": "next", "game_start": later.isoformat(),
                                 "available_at": (later + timedelta(hours=3)).isoformat()}
    combined = score_cohorts([half, second], [first_final, second_final])
    assert combined["scored_slate_dates"] == ["2026-12-07", "2026-12-08"]
    assert combined["paired_deltas"][0]["samples"] == combined["paired_deltas"][0]["games"] == 2
    with pytest.raises(ValueError, match="Duplicate forecast"):
        score_cohorts([half, half], [first_final])
    with pytest.raises(ValueError, match="same comparison"):
        score_cohorts([half, full], [])


def test_paired_game_weighting_does_not_reward_larger_games():
    result, = summarize_deltas({"points": {"a": [(-1, -2), (-1, -2)], "b": [(1, 2)]}})
    assert result["brier_delta"] == pytest.approx(-1 / 3)
    assert result["log_loss_delta"] == pytest.approx(-2 / 3)
    assert result["game_weighted_brier_delta"] == result["game_weighted_log_loss_delta"] == 0


@pytest.mark.parametrize("market", ["points", "assists", "rebounds"])
def test_matchup_forecast_is_paired_and_strictly_pregame(market):
    start = datetime(2026, 12, 14, 23, tzinfo=UTC)
    forecast = start - timedelta(hours=2)
    offer = dict(kind="offer", espn_player_id="player", espn_game_id="game", snapshot_id="offer",
                 market=market, line=6, captured_at=forecast.isoformat(), game_start=start.isoformat(),
                 opponent="BOS")
    final = dict(kind="final", source="espn", player_id="player", game_id="game", market=market,
                 value=7, game_start=start.isoformat(), available_at=(start + timedelta(hours=3)).isoformat())
    history = [
        final | dict(game_id=f"prior-{i}", game_start=(start - timedelta(days=i)).isoformat(),
                     available_at=(start - timedelta(days=i) + timedelta(hours=3)).isoformat(),
                     opponent="BOS" if i <= 2 else "NYK", value=9 if i <= 2 else 4)
        for i in range(1, 7)
    ]
    late = history[2] | dict(opponent="BOS", available_at=forecast.isoformat())
    as_of = forecast + timedelta(minutes=15)
    artifact = freeze({"records": [offer]}, history + [late, final], as_of, comparison="matchup")
    row, = artifact["records"]
    assert artifact == freeze({"records": [offer]}, history, as_of, comparison="matchup")
    assert row["evidence"]["opponent_game_ids"] == ["prior-1", "prior-2"]
    assert row["evidence"]["adjustment_weight"] == pytest.approx(0.16)
    assert row["evidence"]["unadjusted_mean"] == pytest.approx(34 / 6)
    assert row["evidence"]["projected_mean"] > row["evidence"]["unadjusted_mean"]
    assert row["probabilities"]["matchup_adjusted"]["over"] > row["probabilities"]["paired_poisson"]["over"]
    assert row["probabilities"]["matchup_adjusted"]["push"] > 0
    report = score(artifact, [final])
    assert report["research_only"] is True
    assert report["forecast_results"][0]["probabilities"] == row["probabilities"]
    assert report["paired_deltas"][0]["log_loss_delta"] < 0
    assert not score(artifact, [final, final | {"value": 3}])["scores"]

    conflict = history[1] | {"opponent": "NYK"}
    assert freeze({"records": [offer]}, history + [conflict], as_of, comparison="matchup")["excluded"] == {
        "thin_verified_opponent_history": 1,
    }
    assert freeze({"records": [offer | {"opponent": ""}]}, history, as_of, comparison="matchup")["excluded"] == {
        "missing_pregame_opponent": 1,
    }
    assert freeze({"records": [offer]}, history, start, comparison="matchup")["excluded"] == {"not_pregame": 1}


def test_extended_matchup_uses_older_regular_games_without_changing_the_baseline():
    start = datetime(2026, 12, 14, 23, tzinfo=UTC)
    as_of = start - timedelta(hours=1)
    offer = dict(kind="offer", espn_player_id="player", espn_game_id="target", snapshot_id="offer",
                 market="rebounds", line=6.5, captured_at=as_of.isoformat(), game_start=start.isoformat(),
                 opponent="BOS")
    offers = {"records": [offer]}

    def historical(days, opponent, value, season="regular"):
        game_start = as_of - timedelta(days=days)
        return dict(kind="final", source="espn", player_id="player", game_id=f"prior-{days}",
                    market="rebounds", value=value, game_start=game_start.isoformat(),
                    available_at=(game_start + timedelta(hours=3)).isoformat(),
                    opponent=opponent, season_type=season, minutes=30)

    recent = [historical(days, "NYK", 6) for days in range(1, 16)]
    older = [historical(20, "BOS", 12), historical(40, "BOS", 4)]
    rejected = [
        historical(61, "BOS", 99),
        historical(25, "BOS", 99, "preseason"),
        historical(27, "BOS", 99, ""),
        historical(28, "BOS", 99) | {"available_at": as_of.isoformat()},
        historical(29, "BOS", 99), historical(29, "NYK", 99),
    ]
    history = [*recent, *older, *rejected]
    assert not freeze(offers, history, as_of, comparison="matchup")["records"]
    blocked = freeze(offers, recent + older[:1] + rejected, as_of, comparison="extended_matchup")
    assert blocked["excluded"] == {"thin_verified_opponent_history": 1}
    extended = freeze(offers, history, as_of, comparison="extended_matchup")
    row, = extended["records"]
    evidence = row["evidence"]
    assert evidence["game_ids"] == [f"prior-{days}" for days in range(1, 16)]
    assert evidence["opponent_game_ids"] == ["prior-20", "prior-40"]
    assert evidence["opponent_ages_days"] == [20, 40]
    assert evidence["opponent_mean"] > 8
    assert evidence["unadjusted_mean"] == 6
    assert 0 < evidence["adjustment_weight"] < 0.16
    baseline, = freeze(offers, history, as_of)["records"]
    assert row["probabilities"]["paired_poisson"] == baseline["probabilities"]["paired_poisson"]
    final = historical(1, "BOS", 10) | {
        "game_id": "target", "game_start": start.isoformat(),
        "available_at": (start + timedelta(hours=3)).isoformat(),
    }
    report = score(extended, [final])
    assert report["challenger"] == "extended_matchup_adjusted"
    assert report["forecast_results"][0]["probabilities"] == row["probabilities"]
