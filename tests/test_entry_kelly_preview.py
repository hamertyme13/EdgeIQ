from web.application.bankroll_service import entry_kelly_preview, entry_stake_guidance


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
    assert preview["total_bankroll"] == 500 and preview["remaining_open_exposure"] == 10
    args["provider_evidence"] = {"provider_verified": True}
    assert entry_kelly_preview(**args)["stake"] == 9.2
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
