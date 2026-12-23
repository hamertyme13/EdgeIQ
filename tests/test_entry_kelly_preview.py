from decimal import Decimal

from web.application.bankroll_service import (
    entry_kelly_preview,
    entry_stake_guidance,
    overlapping_stakes,
    suggestion_kelly_scenario,
)


def test_suggested_card_quarter_kelly_is_hypothetical_and_capped():
    props = [{"player": name, "sport": "NBA", "game": "AAA @ BBB"} for name in ("A", "B")]
    args = {
        "dashboard": {"bankroll": 500, "pending_entry_exposure": 0},
        "strategy": {"mode": "balanced", "max_wager_pct": 2, "max_open_exposure_pct": 10},
        "payout": {"platform": "PrizePicks", "payout_type": "standard",
                   "payouts": {"2": 3}, "all_hit_probability": 40},
        "props": props, "blocked": False, "daily_paid_stake": 0, "daily_realized_profit": 0,
        "pending_entries": [],
    }
    preview = suggestion_kelly_scenario(**args)
    assert preview["stake"] == 10 and preview["hypothetical"]
    assert preview["available_bankroll"] == 500 and preview["assumed_multiplier"] == 3
    assert suggestion_kelly_scenario(**(args | {"daily_paid_stake": 23.75}))["stake"] == 1.25
    assert suggestion_kelly_scenario(**(args | {"blocked": True}))["stake"] is None
    assert suggestion_kelly_scenario(**(args | {"daily_realized_profit": -25}))["stake"] is None
    assert suggestion_kelly_scenario(**(args | {
        "payout": args["payout"] | {"platform": "Sleeper"},
    }))["stake"] is None
    adjusted = suggestion_kelly_scenario(**(args | {
        "props": [props[0] | {"adjusted_odds": True}, props[1]],
    }))
    assert adjusted["stake"] is None
    assert adjusted["payout_input"] == {"all_hit_probability": 0.4, "stake_cap": 10, "reserved_bankroll": 0}
    assert "payout_input" not in suggestion_kelly_scenario(**(args | {"blocked": True}))
    locked = suggestion_kelly_scenario(**(args | {"blocked": True, "lockdown_preview": True}))
    assert locked["stake"] is None and locked["payout_input"]["lockdown"] is True
    assert "payout_input" not in suggestion_kelly_scenario(**(args | {
        "blocked": True, "lockdown_preview": True, "daily_realized_profit": -25,
    }))
    assert suggestion_kelly_scenario(**(args | {
        "payout": args["payout"] | {"all_hit_probability": 25},
    }))["stake"] == 0


def test_daily_loss_limit_pauses_both_sizing_methods_at_threshold():
    strategy = {"mode": "flat", "unit_size": 10, "max_wager_pct": 2, "max_open_exposure_pct": 10}
    inputs = {
        "dashboard": {"bankroll": 480, "pending_entry_exposure": 20},
        "strategy": strategy, "provider_evidence": {"provider_verified": True},
        "payout": {"all_hit_probability": 60, "displayed_multiplier": 3, "binary_settlement_verified": True},
        "probability_verified": True, "paid_allowed": True, "paper": False,
    }
    assert entry_kelly_preview(**inputs, daily_realized_profit=-24.99)["stake"] > 0
    paused = entry_kelly_preview(**inputs, daily_realized_profit=-25)
    assert paused["daily_loss_limit"] == paused["daily_realized_loss"] == 25
    assert paused["stake"] == 0 and paused["reason"] == "daily_loss_limit"
    assert entry_stake_guidance(
        strategy=strategy, kelly=paused, paid_allowed=True, paper=False, leg_count=2,
    ) == {"stake": 0.0, "message": paused["message"]}


def test_pending_overlap_counts_each_paid_card_once_per_player_and_matchup():
    prop = {"sport": "NBA", "player": "Nikola Jokic", "game": "DEN @ LAL"}
    match = prop | {"player": "Nikola Jokić", "game": "LAL vs DEN"}
    pending = [
        {"wager": 12.5, "props": [match, match]},
        {"wager": 6, "props": [match | {"player": "Other Player"}]},
        {"wager": 20, "entry_mode": "paper", "props": [match]},
        {"wager": 20, "props": [match | {"sport": "WNBA"}]},
    ]
    totals = overlapping_stakes([prop], pending)
    assert totals == {"player": Decimal("12.5"), "game": Decimal("18.5")}
    strategy = {"mode": "flat", "unit_size": 10, "max_wager_pct": 5, "max_open_exposure_pct": 10}
    preview = entry_kelly_preview(
        dashboard={"bankroll": 481.5, "pending_entry_exposure": 18.5},
        strategy=strategy, payout={}, provider_evidence={}, probability_verified=False,
        paid_allowed=True, paper=False, overlapping_paid_stakes=totals,
    )
    assert preview["remaining_player_stake"] == 2.5
    assert preview["remaining_game_stake"] == 1.5
    assert entry_stake_guidance(
        strategy=strategy, kelly=preview, paid_allowed=True, paper=False, leg_count=2,
    )["stake"] == 1.5


def test_balanced_stake_uses_remaining_budget_without_claiming_kelly():
    args = {
        "strategy": {"mode": "balanced", "unit_size": 10, "max_wager_pct": 5},
        "kelly": {"available_bankroll": 500, "remaining_open_exposure": 3.239, "stake": 0},
        "paid_allowed": True, "paper": False, "leg_count": 3,
    }
    result = entry_stake_guidance(**args)
    assert result["stake"] == 3.23
    assert "Not a Kelly estimate" in result["message"]
    assert entry_stake_guidance(**(args | {"paid_allowed": False}))["stake"] == 0
    assert entry_stake_guidance(**(args | {"paper": True}))["stake"] == 0


def test_preview_does_not_double_count_reserves_or_accept_user_payout_as_verified():
    args = {
        "dashboard": {"bankroll": 460, "pending_entry_exposure": 40},
        "strategy": {"mode": "kelly", "max_wager_pct": 5, "max_open_exposure_pct": 15},
        "payout": {"all_hit_probability": 60, "displayed_multiplier": 3, "binary_settlement_verified": True},
        "provider_evidence": {"verified": True, "provider_verified": False},
        "probability_verified": True, "paid_allowed": True, "paper": False,
    }
    preview = entry_kelly_preview(**args)
    assert preview["stake"] == 0 and preview["reason"] == "unverified_payout"
    both_missing = entry_kelly_preview(**(args | {"probability_verified": False}))
    assert both_missing["missing_evidence"] == ["unverified_payout", "unverified_probability"]
    assert both_missing["stake"] == 0
    assert preview["total_bankroll"] == 500 and preview["remaining_open_exposure"] == 10
    args["provider_evidence"] = {"provider_verified": True}
    assert entry_kelly_preview(**args)["stake"] == 9.2
    daily = entry_kelly_preview(**args, daily_paid_stake=23.75)
    assert daily["remaining_daily_stake"] == daily["stake"] == 1.25
    assert entry_kelly_preview(**args, daily_paid_stake=26)["stake"] == 0
    assert entry_stake_guidance(
        strategy=args["strategy"] | {"mode": "flat", "unit_size": 10},
        kelly=daily, paid_allowed=True, paper=False, leg_count=2,
    )["stake"] == 1.25
    for balance, expected in [(2.347, 2.34), (0, 0)]:
        capped = entry_kelly_preview(**args, provider_available_balance=balance)
        assert capped["stake"] == expected
        guidance = entry_stake_guidance(
            strategy=args["strategy"] | {"mode": "flat", "unit_size": 10},
            kelly=capped, paid_allowed=True, paper=False, leg_count=2,
        )
        assert guidance["stake"] == expected
    assert entry_kelly_preview(**(args | {"probability_verified": False}))["stake"] == 0
    assert entry_kelly_preview(**(args | {"paper": True}))["stake"] == 0
    assert entry_kelly_preview(**(args | {"paid_allowed": False}))["stake"] == 0


def test_flex_preview_requires_complete_verified_distribution():
    args = {
        "dashboard": {"bankroll": 100, "pending_entry_exposure": 0},
        "strategy": {"mode": "kelly", "max_wager_pct": 2, "max_open_exposure_pct": 10},
        "provider_evidence": {"provider_verified": True},
        "probability_verified": True, "paid_allowed": True, "paper": False,
    }
    payout = {
        "payout_type": "flex",
        "binary_settlement_verified": True,
        "settlement_outcomes": [
            {"probability": "0.5", "gross_multiplier": "0"},
            {"probability": "0.2", "gross_multiplier": "0.5"},
            {"probability": "0.1", "gross_multiplier": "1"},
            {"probability": "0.2", "gross_multiplier": "5"},
        ],
    }
    assert entry_kelly_preview(**args, payout=payout)["reason"] == "settlement_distribution_missing"
    payout["settlement_distribution_verified"] = True
    result = entry_kelly_preview(**args, payout=payout)
    assert result["reason"] == "sized"
    assert 0 < result["stake"] <= 2
    payout["settlement_outcomes"].pop()
    assert entry_kelly_preview(**args, payout=payout)["reason"] == "invalid_inputs"
