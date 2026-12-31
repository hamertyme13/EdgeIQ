from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from analytics.kelly_probability_validation import SettlementForecast, capture_power_play_shadow, evaluate_holdout

DAY = datetime(2026, 12, 1, tzinfo=UTC)
OUTCOMES = frozenset({"full_win", "loss", "refund"})
ROW = SettlementForecast(
    "card", DAY + timedelta(hours=1), DAY + timedelta(hours=2), DAY + timedelta(hours=3),
    {"full_win": .8, "loss": .1, "refund": .1},
    {"full_win": .4, "loss": .5, "refund": .1}, "full_win", True,
)


def evaluate(rows):
    return evaluate_holdout(rows, trained_through=DAY, outcomes=OUTCOMES)


def test_full_distribution_scoring_does_not_claim_sample_readiness():
    report = evaluate([ROW])
    assert report["model_brier"] == pytest.approx(.06)
    assert report["beats_baseline_on_both"]
    assert not report["minimum_samples_met"]
    assert report["offline_only"]
    assert report["outcomes"]["refund"]["observed_count"] == 0


@pytest.mark.parametrize("row", [
    replace(ROW, forecast_at=DAY),
    replace(ROW, forecast_at=ROW.settled_at),
    replace(ROW, settlement_verified=False),
    replace(ROW, model={"full_win": .8, "loss": .2}),
    replace(ROW, model={"full_win": .8, "loss": .2, "refund": .2}),
])
def test_rejects_leakage_unverified_and_malformed_distributions(row):
    with pytest.raises(ValueError):
        evaluate([row])


def test_rejects_duplicate_cards():
    with pytest.raises(ValueError, match="unique"):
        evaluate([ROW, ROW])


def test_shadow_capture_freezes_only_eligible_pregame_diagnostics():
    props = [
        {"player": name, "game_time": (DAY + timedelta(hours=2)).isoformat(),
         "line": 20.5, "direction": "Over", "offer_snapshot_id": name, "provider_offer_verified": True}
        for name in ("Player One", "Player Two")
    ]
    payout = {"all_hit_probability": 31, "independent_all_hit_probability": 27}
    args = {"platform": "PrizePicks", "payout_type": "standard",
            "captured_at": DAY.isoformat(), "model_version": "fixture"}
    result = capture_power_play_shadow(props, payout, **args)
    assert result["model_all_hit"] == .31
    assert result["eligible_for_live_kelly"] is False
    assert capture_power_play_shadow(props[::-1], payout, **args)["card_key"] == result["card_key"]
    assert capture_power_play_shadow([props[0] | {"line": 20}, props[1]], payout, **args) is None
    assert capture_power_play_shadow(props, payout, **(args | {"captured_at": props[0]["game_time"]})) is None
