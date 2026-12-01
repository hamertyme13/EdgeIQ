from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal, InvalidOperation

from analytics.kelly import size_kelly

from repository.repositories.bankroll_transaction_repository import BankrollTransactionRepository


def entry_stake_guidance(
    *, strategy: dict, kelly: dict, paid_allowed: bool, paper: bool, leg_count: int,
) -> dict:
    mode = strategy["mode"]
    if paper or mode == "paper":
        return {"stake": 0.0, "message": "Paper cards do not use bankroll."}
    if not paid_allowed:
        return {"stake": 0.0, "message": "No paid stake suggested. This card did not clear paid-entry checks."}
    if mode == "kelly":
        return {"stake": kelly["stake"], "message": kelly["message"]}
    available = Decimal(str(kelly["available_bankroll"]))
    unit = Decimal(str(strategy["unit_size"]))
    if mode == "conservative":
        unit = min(unit, available * Decimal(".01"))
    elif mode == "aggressive":
        unit *= 2
    if mode in {"balanced", "conservative"}:
        unit *= Decimal(".45" if leg_count >= 4 else ".65" if leg_count == 3 else ".85")
    cap = min(available * min(Decimal(".02"), Decimal(str(strategy["max_wager_pct"])) / 100),
              Decimal(str(kelly["remaining_open_exposure"])))
    provider_balance = kelly.get("provider_available_balance")
    if provider_balance is not None:
        cap = min(cap, Decimal(str(provider_balance)))
    stake = int(max(Decimal(0), min(unit, cap)) * 100) / 100
    return {"stake": stake, "message": (
        f"{mode.title()} strategy budget, limited by bankroll and open exposure. Not a Kelly estimate."
        if stake else "No stake is available within the bankroll and exposure limits."
    )}


def entry_kelly_preview(
    *, dashboard: dict, strategy: dict, payout: dict, provider_evidence: dict,
    probability_verified: bool, paid_allowed: bool, paper: bool,
    provider_available_balance: float | None = None,
) -> dict:
    """Read-only sizing; the dashboard balance already excludes reserved wagers."""
    zero = Decimal(0)
    available = max(zero, Decimal(str(dashboard.get("bankroll") or 0)))
    reserved = max(zero, Decimal(str(dashboard.get("pending_entry_exposure") or 0)))
    total = available + reserved
    entry_risk = min(Decimal(".02"), Decimal(str(strategy["max_wager_pct"])) / 100)
    open_risk = min(Decimal(".10"), Decimal(str(strategy["max_open_exposure_pct"])) / 100)
    open_remaining = max(zero, total * open_risk - reserved)
    provider_cap = None
    if provider_available_balance is not None:
        balance = Decimal(str(provider_available_balance))
        provider_cap = max(zero, balance) if balance.is_finite() else zero
    preview = {
        "stake": 0.0, "available_bankroll": float(available), "total_bankroll": float(total),
        "reserved_bankroll": float(reserved), "remaining_open_exposure": float(open_remaining),
        "kelly_fraction": 0.25, "read_only": True,
        "provider_available_balance": float(provider_cap) if provider_cap is not None else None,
    }
    if paper or strategy.get("mode") == "paper":
        return preview | {"reason": "paper_only", "message": "Paper entries do not use bankroll."}
    if not provider_evidence.get("provider_verified"):
        return preview | {"reason": "unverified_payout", "message": "Kelly sizing requires a provider-verified payout for this exact card."}
    if not probability_verified:
        return preview | {"reason": "unverified_probability", "message": "Kelly sizing requires a validated complete-card probability."}
    if not paid_allowed:
        return preview | {"reason": "risk_blocked", "message": "This card did not clear paid-entry risk checks."}
    try:
        if payout.get("settlement_distribution_verified") is True and payout.get("settlement_outcomes"):
            outcomes = [
                (Decimal(str(row["probability"])), Decimal(str(row["gross_multiplier"])))
                for row in payout["settlement_outcomes"]
            ]
        elif payout.get("binary_settlement_verified") is True and payout.get("payout_type", "standard") == "standard":
            probability = Decimal(str(payout.get("all_hit_probability"))) / 100
            multiplier = Decimal(str(payout.get("displayed_multiplier")))
            if not multiplier.is_finite() or multiplier <= 1:
                return preview | {"reason": "invalid_inputs", "message": "The card payout is invalid."}
            outcomes = [(probability, multiplier), (1 - probability, zero)]
        else:
            return preview | {"reason": "settlement_distribution_missing", "message": "The verified settlement outcome distribution is incomplete."}
    except (InvalidOperation, KeyError, ValueError, TypeError):
        return preview | {"reason": "invalid_inputs", "message": "The card probability or payout is invalid."}
    result = size_kelly(
        outcomes,
        available_bankroll=available, maximum_entry_risk=entry_risk,
        exposure_limits=(open_remaining,) if provider_cap is None else (open_remaining, provider_cap),
        inputs_verified=True,
    )
    messages = {
        "invalid_inputs": "The verified settlement probabilities or payouts are invalid.",
        "no_positive_edge": "The verified settlement outcomes do not have positive expected value.",
        "no_stake_available": "No stake is available within the bankroll and exposure limits.",
        "below_minimum": "The suggested stake is below the minimum.",
        "sized": "Quarter Kelly preview; no bankroll has been reserved.",
    }
    return preview | {"stake": float(result.stake), "reason": result.reason,
                      "message": messages[result.reason]}


def update_bankroll_payload(
    amount: float,
    *,
    set_starting_bankroll: Callable[[float], object],
    dashboard: Callable[[float], dict],
) -> dict:
    set_starting_bankroll(amount)
    return dashboard(amount)


def bankroll_transactions_payload(dashboard: Callable[[], dict]) -> dict:
    return {
        "summary": BankrollTransactionRepository.summary(),
        "transactions": BankrollTransactionRepository.all(),
        "dashboard": dashboard(),
    }


def save_bankroll_transaction_payload(
    transaction_type: str,
    amount: float,
    note: str,
    *,
    dashboard: Callable[[], dict],
) -> dict:
    transaction = BankrollTransactionRepository.save(transaction_type, amount, note)
    return {
        "transaction": transaction,
        "summary": BankrollTransactionRepository.summary(),
        "dashboard": dashboard(),
    }


def update_bankroll_strategy_payload(
    strategy: dict,
    *,
    save_setting: Callable[[str, str], object],
    serialize: Callable[[dict], str],
    load_strategy: Callable[[], dict],
) -> dict:
    save_setting("bankroll_strategy", serialize(strategy))
    return {"strategy": load_strategy()}


def update_loss_protection_payload(
    enabled: bool,
    *,
    save_setting: Callable[[str, str], object],
    load_protection: Callable[[], dict],
) -> dict:
    save_setting("loss_protection_enabled", "true" if enabled else "false")
    return load_protection()
