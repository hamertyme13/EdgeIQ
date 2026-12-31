from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from analytics.kelly_backtest import ReplayCard, replay_strategies


def card(day, payout):
    placed = datetime(2026, 11, day, tzinfo=UTC)
    return ReplayCard(
        placed - timedelta(hours=1), placed, placed + timedelta(hours=3),
        tuple((Decimal(p), Decimal(m)) for p, m in ((".55", "2"), (".05", "1"), (".4", "0"))),
        Decimal(payout), True,
    )


def replay(cards):
    return replay_strategies(cards, starting_bankroll=Decimal(100), flat_stake=Decimal(1))


def test_replay_sorts_cards_and_preserves_refunds():
    report = replay([card(3, 2), card(2, 1), card(1, 0)])
    assert report["simulated"]
    assert len(report["strategies"]) == 6
    flat = report["strategies"]["flat"]
    assert flat["ending_bankroll"] == 100
    assert flat["maximum_drawdown"] == Decimal(".01")
    assert flat["profit_factor"] == flat["longest_losing_streak"] == 1
    assert report["strategies"]["full_kelly"]["maximum_drawdown"] == Decimal(".02")


def test_replay_rejects_overlap_and_future_evidence():
    original = card(1, 0)
    with pytest.raises(ValueError, match="overlapping"):
        replay([original, card(1, 2)])
    with pytest.raises(ValueError, match="verified evidence"):
        replay([replace(original, forecast_at=original.settled_at)])
    with pytest.raises(ValueError, match="verified evidence"):
        replay([replace(original, evidence_verified=False)])


def test_replay_never_rounds_up_to_platform_minimum():
    report = replay([replace(card(1, 2), minimum_stake=Decimal(3))])
    assert all(policy["cards_staked"] == 0 for policy in report["strategies"].values())
