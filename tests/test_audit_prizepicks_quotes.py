from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from pydantic import ValidationError

from web.application import prizepicks_quote_service
from web.application.prizepicks_quote_service import compare_flex_quotes, quote_origin
from web.routers import entries


def test_receipt_attestation_is_required_by_ledger_endpoint(monkeypatch):
    with pytest.raises(ValidationError):
        entries.LegacyPowerQuoteConfirmation(multiplier="13", receipt_confirmed=False)
    confirm = MagicMock(return_value={"status": "confirmed"})
    monkeypatch.setattr(entries, "confirm_legacy_power_quote", confirm)
    payload = entries.LegacyPowerQuoteConfirmation(multiplier="13", promotion="none", receipt_confirmed=True)
    assert entries.confirm_prizepicks_quote(42, payload) == {"status": "confirmed"}
    confirm.assert_called_once_with(42, Decimal(13), "none")


def test_flex_comparables_separate_overlap_and_preserve_missing_tiers():
    prop = {"sport": "NBA", "game": "A@B", "game_time": "2026-12-01T21:00:00Z",
            "line_offer_type": "standard", "stat": "Points", "direction": "Over", "line": 20.5}

    def card(second_game, schedule):
        return {"props": [prop | {"player": "Player One"},
                          prop | {"player": "Player Two", "game": second_game}],
                "payout_analysis": {"source": "user_entered_payout", "payouts": schedule}}

    same_game = card("B@A", {"2": 2, "1": .5})
    report = compare_flex_quotes([same_game, same_game, card("C@D", {"2": 2.2}), card("", {"2": 2})])
    assert report["excluded"] == {"duplicate_card": 1, "missing_or_ambiguous_leg_metadata": 1}
    groups = {row["legs_per_game"]: row for row in report["groups"]}
    assert groups[(2,)]["payouts_by_wins"]["1"]["median"] == .5
    assert "1" not in groups[(1, 1)]["payouts_by_wins"]


def test_quote_inventory_distinguishes_explicit_schedules_from_estimates():
    schedule = {"payouts": {"2": 3}}
    assert quote_origin({"payout_analysis": schedule | {"source": "user_entered_payout"}}, {}) == (
        "explicit_user_entered_schedule"
    )
    assert quote_origin({}, schedule | {"source": "official_base_schedule"}) == "base_or_scaled_schedule"
    assert quote_origin({}, schedule | {"source": "exact_offer_snapshot"}) == "legacy_exact_label_unverified"
    assert quote_origin({"prizepicks_payout_quote": {
        "schema_version": 1, "source": "user_entered_payout", "promotion": "none",
        "payouts_by_win_count": {"2": 3}, "provider_verified": False,
    }}, {}) == "explicit_user_entered_schedule"
    assert quote_origin({}, {"source": "user_entered_multiplier"}) == "multiplier_without_quote_provenance"
    assert quote_origin({"payout_analysis": {"source": "user_entered_payout", "payouts": {"2": -1}}}, {}) == (
        "invalid_or_missing_entered_schedule"
    )


def test_entry_history_requires_five_comparable_quotes_per_tier(monkeypatch):
    def legs(suffix):
        return [
            {"sport": "NBA", "game": game, "game_time": "2026-12-01T21:00:00Z",
             "line_offer_type": "standard", "stat": "Points", "direction": "Over", "line": 20.5,
             "player": f"Player {index} {suffix}"}
            for index, game in enumerate(("A@B", "C@D"))
        ]

    def snapshot(index, promo="none"):
        return ({"props": legs(index), "prizepicks_payout_quote": {
            "schema_version": 1, "source": "user_entered_payout", "promotion": promo,
            "payouts_by_win_count": {"2": 2 + index / 10} | ({"1": .5} if index else {}),
        }}, {})

    session = MagicMock()
    monkeypatch.setattr(prizepicks_quote_service, "SessionLocal", session)
    execute = session.return_value.__enter__.return_value.execute
    execute.return_value = [snapshot(i) for i in range(4)] + [snapshot(5, "applied")]
    args = {"payout_type": "flex", "promotion": "none"}
    assert prizepicks_quote_service.payout_history(legs("Draft"), **args)["status"] == "insufficient"
    execute.return_value.append(snapshot(4))
    result = prizepicks_quote_service.payout_history(legs("Draft"), **args)
    assert result["status"] == "estimated"
    assert not result["provider_verified"]
    assert result["payouts_by_wins"] == {"2": {"samples": 5, "min": 2, "median": 2.2, "max": 2.4}}


def test_legacy_confirmation_preserves_economics_and_cannot_overwrite(monkeypatch):
    entry = SimpleNamespace(
        platform="PrizePicks", payout_type="standard", entry_mode="real", placed_at=True,
        status="Settled", wager=5, multiplier=13, profit=-5, audit_snapshot='{"prior": true}',
        payout_table_snapshot="{}",
    )
    factory = MagicMock()
    session = factory.begin.return_value.__enter__.return_value
    session.scalar.return_value = entry
    session.scalars.return_value.all.return_value = list(range(6))
    monkeypatch.setattr(prizepicks_quote_service, "SessionLocal", factory)
    confirm = prizepicks_quote_service.confirm_legacy_power_quote
    with pytest.raises(ValueError, match="must match"):
        confirm(1, Decimal(12), "none")
    assert entry.audit_snapshot == '{"prior": true}'
    assert confirm(1, Decimal(13), "none")["status"] == "confirmed"
    assert confirm(1, Decimal(13), "none")["status"] == "already_confirmed"
    assert quote_origin(entry.audit_snapshot, entry.payout_table_snapshot) == "explicit_user_entered_schedule"
    assert (entry.wager, entry.multiplier, entry.profit, entry.status) == (5, 13, -5, "Settled")
    with pytest.raises(ValueError, match="not overwritten"):
        confirm(1, Decimal(13), "applied")
