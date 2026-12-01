"""
Kelly Criterion bet sizing.

Given the sportsbook odds and your estimated win probability, returns:
  - full Kelly fraction (% of bankroll to wager)
  - half Kelly (conservative recommendation)
  - suggested dollar wager given a bankroll

Formula: f* = (b·p - q) / b
  where b = net odds (profit per $1 wagered), p = win prob, q = 1 - p
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal, InvalidOperation


@dataclass(frozen=True)
class KellySizing:
    stake: Decimal
    available_bankroll: Decimal
    remaining_bankroll: Decimal
    maximum_stake: Decimal
    full_fraction: Decimal | None
    fractional_fraction: Decimal | None
    risk_adjusted_fraction: Decimal
    expected_roi: Decimal | None
    expected_profit: Decimal | None
    break_even_probability: Decimal | None
    reason: str


def size_kelly(
    outcomes: list[tuple[Decimal, Decimal]],
    *,
    available_bankroll: Decimal,
    maximum_entry_risk: Decimal,
    fraction: Decimal = Decimal("0.25"),
    exposure_limits: tuple[Decimal, ...] = (),
    increment: Decimal = Decimal("0.01"),
    minimum_stake: Decimal = Decimal("0.01"),
    inputs_verified: bool = False,
) -> KellySizing:
    """Size a stake from mutually exclusive (probability, gross payout) pairs."""
    zero, one = Decimal(0), Decimal(1)
    available = zero

    def result(reason, *, stake=zero, cap=zero, full=None, fractional=None, roi=None, break_even=None):
        return KellySizing(stake, available, available - stake, cap, full, fractional,
                           stake / available if available else zero, roi,
                           stake * roi if roi is not None else None, break_even, reason)

    try:
        available = Decimal(str(available_bankroll))
        if not available.is_finite() or available < zero:
            available = zero
            return result("invalid_inputs")
        risk, fraction, increment, minimum_stake, *limits = map(
            lambda value: Decimal(str(value)),
            (maximum_entry_risk, fraction, increment, minimum_stake, *exposure_limits),
        )
        rows = [(Decimal(str(p)), Decimal(str(payout))) for p, payout in outcomes]
        if (not all(value.is_finite() for value in (risk, fraction, increment, minimum_stake, *limits))
                or not zero <= risk <= one or not zero <= fraction <= one
                or increment <= zero or minimum_stake < zero or any(value < zero for value in limits)
                or not rows or any(not p.is_finite() or not payout.is_finite()
                                   or not zero <= p <= one or payout < zero for p, payout in rows)
                or sum(p for p, _ in rows) != one):
            return result("invalid_inputs")
        if not inputs_verified:
            return result("unverified_inputs")
        cap = (min(available * risk, *limits) if limits else available * risk)
        cap = (cap / increment).to_integral_value(rounding=ROUND_DOWN) * increment
        roi = sum(p * (payout - one) for p, payout in rows)
        active = [(p, payout) for p, payout in rows if p]
        payouts = sorted({payout for _, payout in rows})
        break_even = one / payouts[1] if len(payouts) == 2 and payouts[0] == zero and payouts[1] > one else None
        if roi <= zero:
            return result("no_positive_edge", cap=cap, full=zero, fractional=zero, roi=roi, break_even=break_even)
        if break_even is not None:
            probability = sum(p for p, payout in rows if payout == payouts[1])
            full = min(one, max(zero, (payouts[1] * probability - one) / (payouts[1] - one)))
        else:
            # The derivative of expected log growth is monotone on its feasible interval.
            low, high = zero, one if all(payout > zero for _, payout in active) else Decimal("0.999999999")
            for _ in range(70):
                mid = (low + high) / 2
                gradient = sum(p * (payout - one) / (one + mid * (payout - one)) for p, payout in active)
                if gradient > zero:
                    low = mid
                else:
                    high = mid
            full = low
        fractional = full * fraction
        amount = (min(available * fractional, cap) / increment).to_integral_value(rounding=ROUND_DOWN) * increment
        reason = "sized" if amount >= minimum_stake and amount > zero else (
            "below_minimum" if amount else "no_stake_available"
        )
        return result(reason, stake=amount if reason == "sized" else zero, cap=cap,
                      full=full, fractional=fractional, roi=roi, break_even=break_even)
    except (InvalidOperation, ValueError, TypeError):
        return result("invalid_inputs")


def kelly_fraction(american_odds: int, win_probability: float) -> float:
    """
    Return the full Kelly fraction (0–1) for a bet.

    Args:
        american_odds:   American-style odds (e.g. -110, +150)
        win_probability: Estimated win probability as a decimal (e.g. 0.55)

    Returns:
        Kelly fraction clipped to [0, 1].  Negative values (no edge) → 0.
    """
    b = american_odds / 100 if american_odds > 0 else 100 / abs(american_odds)

    p = win_probability
    q = 1 - p

    f = (b * p - q) / b
    return max(0.0, min(1.0, f))


def half_kelly(american_odds: int, win_probability: float) -> float:
    """Return the half-Kelly fraction (conservative standard practice)."""
    return kelly_fraction(american_odds, win_probability) / 2


def suggested_wager(
    american_odds: int,
    win_probability: float,
    bankroll: float,
    use_half: bool = True,
) -> float:
    """
    Return the suggested dollar wager.

    Args:
        american_odds:   Sportsbook odds.
        win_probability: Your estimated win probability (decimal).
        bankroll:        Current bankroll in dollars.
        use_half:        If True, use half-Kelly (recommended default).

    Returns:
        Suggested wager rounded to 2 decimal places.
    """
    fraction = half_kelly(american_odds, win_probability) if use_half else kelly_fraction(american_odds, win_probability)
    return round(fraction * bankroll, 2)


def breakeven_probability(american_odds: int) -> float:
    """
    Return the minimum win probability required to break even at these odds.
    This is simply the implied probability (vig-inclusive).
    """
    if american_odds > 0:
        return 100 / (american_odds + 100)
    return abs(american_odds) / (abs(american_odds) + 100)
