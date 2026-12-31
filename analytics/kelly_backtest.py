"""Offline chronological staking replay on verified, non-overlapping cards."""

from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_DOWN, Decimal

from analytics.kelly import size_kelly

ZERO = Decimal(0)
CENT = Decimal(".01")


@dataclass(frozen=True)
class ReplayCard:
    forecast_at: datetime
    placed_at: datetime
    settled_at: datetime
    outcomes: tuple[tuple[Decimal, Decimal], ...]
    realized_gross_multiplier: Decimal
    evidence_verified: bool
    minimum_stake: Decimal = CENT


def replay_strategies(
    cards: list[ReplayCard], *, starting_bankroll: Decimal, flat_stake: Decimal,
    fixed_fraction: Decimal = Decimal(".01"), max_entry_risk: Decimal = Decimal(".02"),
) -> dict:
    """Compare policies on the same cohort. Multipliers are gross of stake."""
    if (not all(x.is_finite() for x in (starting_bankroll, flat_stake, fixed_fraction, max_entry_risk))
            or starting_bankroll <= ZERO or flat_stake < ZERO
            or not ZERO <= fixed_fraction <= 1 or not ZERO <= max_entry_risk <= 1):
        raise ValueError("Invalid replay bankroll or stake limits.")
    if any(t.utcoffset() is None for c in cards for t in (c.forecast_at, c.placed_at, c.settled_at)):
        raise ValueError("Replay timestamps must include a timezone.")
    cohort = sorted(cards, key=lambda c: c.placed_at)
    for index, card in enumerate(cohort):
        if not card.evidence_verified or not card.forecast_at <= card.placed_at < card.settled_at:
            raise ValueError("Replay requires verified evidence captured before settlement.")
        if index and cohort[index - 1].settled_at > card.placed_at:
            raise ValueError("This replay does not support overlapping open cards.")
        validation = size_kelly(list(card.outcomes), available_bankroll=starting_bankroll,
                                maximum_entry_risk=max_entry_risk, minimum_stake=card.minimum_stake)
        if (validation.reason == "invalid_inputs" or card.minimum_stake <= ZERO
                or not card.realized_gross_multiplier.is_finite()
                or card.realized_gross_multiplier not in {payout for _, payout in card.outcomes}):
            raise ValueError("Replay card has invalid probabilities, stake minimum, or payout.")

    policies = {"flat": None, "fixed_percentage": None, "eighth_kelly": Decimal(".125"),
                "quarter_kelly": Decimal(".25"), "half_kelly": Decimal(".5"), "full_kelly": Decimal(1)}
    results = {}
    for name, fraction in policies.items():
        balance = peak = starting_bankroll
        total_staked = gains = losses = drawdown = ZERO
        count = streak = longest_streak = 0
        for card in cohort:
            if fraction is None:
                target = flat_stake if name == "flat" else balance * fixed_fraction
                stake = min(target, balance * max_entry_risk).quantize(CENT, rounding=ROUND_DOWN)
            else:
                stake = size_kelly(
                    list(card.outcomes), available_bankroll=balance, maximum_entry_risk=max_entry_risk,
                    fraction=fraction, minimum_stake=card.minimum_stake, inputs_verified=True,
                ).stake
            if stake < card.minimum_stake:
                continue
            profit = stake * (card.realized_gross_multiplier - 1)
            total_staked += stake
            count += 1
            gains += max(ZERO, profit)
            losses += max(ZERO, -profit)
            streak = streak + 1 if profit < ZERO else 0 if profit > ZERO else streak
            longest_streak = max(longest_streak, streak)
            balance += profit
            peak = max(peak, balance)
            drawdown = max(drawdown, (peak - balance) / peak)
        results[name] = {
            "ending_bankroll": balance, "total_return": (balance - starting_bankroll) / starting_bankroll,
            "roi": (balance - starting_bankroll) / total_staked if total_staked else None,
            "maximum_drawdown": drawdown, "longest_losing_streak": longest_streak,
            "average_stake": total_staked / count if count else ZERO,
            "profit_factor": gains / losses if losses else None, "cards_staked": count,
        }
    return {"simulated": True, "cards": len(cohort), "strategies": results}
