from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal, InvalidOperation

from analytics.kelly import size_kelly
from repository.repositories.bankroll_transaction_repository import BankrollTransactionRepository
from utils.entity_normalization import canonical_matchup_key, canonical_person_key


def capture_kelly_evidence(analysis: dict, *, captured_at: str, platform: str) -> dict:
    """Preserve card estimates and provenance without promoting them to verified evidence."""
    comparison = analysis.get("platform_value") or {}
    selected: dict = next((row for row in comparison.get("platforms", [])
                     if row.get("platform") == platform), {})
    payout = selected.get("payout_analysis") or {}
    provenance = selected.get("payout_evidence") or {}
    model = analysis.get("model_payout_analysis") or {}
    preview = analysis.get("kelly_preview") or {}
    return {
        "schema_version": 1,
        "captured_at": captured_at,
        "capture_context": "before_edgeiq_recording",
        "platform": platform,
        "payout": {
            "source": provenance.get("source", "unavailable"),
            "capture_method": provenance.get("capture_method", "unavailable"),
            "provider_verified": False,
            "settlement_rules_verified": False,
            "payouts_by_win_count": dict(payout.get("payouts") or {}),
        },
        "probability": {
            "release_validated": False,
            "estimated_all_hit_pct": model.get("all_hit_probability"),
            "estimated_profit_pct": model.get("profit_probability"),
            "correlation_adjusted": model.get("correlation_adjusted") is True,
        },
        "sizing": {
            "kelly_stake": preview.get("stake"),
            "kelly_reason": preview.get("reason"),
            "strategy_stake": (analysis.get("stake_guidance") or {}).get("stake"),
        },
    }


def overlapping_stakes(props: list[dict], pending_entries: list[dict]) -> dict[str, Decimal]:
    """Return the highest open stake on any player or matchup in the draft."""
    def keys(legs: list[dict], field: str) -> set[tuple[str, str]]:
        normalize = canonical_person_key if field == "player" else canonical_matchup_key
        return {(str(leg.get("sport") or "").upper(), key) for leg in legs
                if (key := normalize(leg.get(field))) and (field == "player" or "@" in key)}

    result = {}
    for field in ("player", "game"):
        totals = dict.fromkeys(keys(props, field), Decimal(0))
        for entry in pending_entries:
            if entry.get("entry_mode", "real") != "real":
                continue
            wager = Decimal(str(entry.get("wager") or 0))
            for key in totals.keys() & keys(entry.get("props") or [], field):
                totals[key] += wager
        if totals:
            result[field] = max(totals.values())
    return result


def entry_stake_guidance(
    *, strategy: dict, kelly: dict, paid_allowed: bool, paper: bool, leg_count: int,
) -> dict:
    mode = strategy["mode"]
    if paper or mode == "paper":
        return {"stake": 0.0, "message": "Paper cards do not use bankroll."}
    if kelly.get("reason") == "daily_loss_limit":
        return {"stake": 0.0, "message": kelly["message"]}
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
    for key in ("remaining_daily_stake", "remaining_player_stake", "remaining_game_stake"):
        remaining = kelly.get(key)
        if remaining is not None:
            cap = min(cap, Decimal(str(remaining)))
    stake = int(max(Decimal(0), min(unit, cap)) * 100) / 100
    return {"stake": stake, "message": (
        f"{mode.title()} strategy budget, subject to bankroll and stake limits. Not a Kelly estimate."
        if stake else "No stake is available within the bankroll and exposure limits."
    )}


def entry_kelly_preview(
    *, dashboard: dict, strategy: dict, payout: dict, provider_evidence: dict,
    probability_verified: bool, paid_allowed: bool, paper: bool,
    provider_available_balance: float | None = None,
    daily_paid_stake: float | None = None,
    daily_realized_profit: float | None = None,
    overlapping_paid_stakes: dict[str, Decimal] | None = None,
) -> dict:
    """Read-only sizing; the dashboard balance already excludes reserved wagers."""
    zero = Decimal(0)
    available = max(zero, Decimal(str(dashboard.get("bankroll") or 0)))
    reserved = max(zero, Decimal(str(dashboard.get("pending_entry_exposure") or 0)))
    total = available + reserved
    realized_loss = max(zero, -Decimal(str(daily_realized_profit))) if daily_realized_profit is not None else None
    daily_loss_limit = total * Decimal(".05")
    entry_risk = min(Decimal(".02"), Decimal(str(strategy["max_wager_pct"])) / 100)
    open_risk = min(Decimal(".10"), Decimal(str(strategy["max_open_exposure_pct"])) / 100)
    open_remaining = max(zero, total * open_risk - reserved)
    daily_remaining = (
        max(zero, total * Decimal(".05") - Decimal(str(daily_paid_stake)))
        if daily_paid_stake is not None else None
    )
    overlap = overlapping_paid_stakes or {}
    player_risk = min(Decimal(".03"), Decimal(str(strategy.get("max_player_exposure_pct", 3))) / 100)
    player_remaining = max(zero, total * player_risk - overlap["player"]) if "player" in overlap else None
    game_remaining = max(zero, total * Decimal(".04") - overlap["game"]) if "game" in overlap else None
    provider_cap = None
    if provider_available_balance is not None:
        balance = Decimal(str(provider_available_balance))
        provider_cap = max(zero, balance) if balance.is_finite() else zero
    preview = {
        "stake": 0.0, "available_bankroll": float(available), "total_bankroll": float(total),
        "reserved_bankroll": float(reserved), "remaining_open_exposure": float(open_remaining),
        "kelly_fraction": 0.25, "read_only": True,
        "provider_available_balance": float(provider_cap) if provider_cap is not None else None,
        "remaining_daily_stake": float(daily_remaining) if daily_remaining is not None else None,
        "daily_realized_loss": float(realized_loss) if realized_loss is not None else None,
        "daily_loss_limit": float(daily_loss_limit),
        "remaining_player_stake": float(player_remaining) if player_remaining is not None else None,
        "remaining_game_stake": float(game_remaining) if game_remaining is not None else None,
    }
    if paper or strategy.get("mode") == "paper":
        return preview | {"reason": "paper_only", "message": "Paper entries do not use bankroll."}
    if realized_loss is not None and realized_loss > zero and realized_loss >= daily_loss_limit:
        return preview | {
            "reason": "daily_loss_limit",
            "message": "Stake suggestions paused: today's net settled losses reached the daily loss limit.",
        }
    missing_evidence = []
    if provider_evidence.get("provider_verified") is not True:
        missing_evidence.append(("unverified_payout", "a provider-verified payout for this exact card"))
    if probability_verified is not True:
        missing_evidence.append(("unverified_probability", "validated probabilities for the card's settlement outcomes"))
    if missing_evidence:
        return preview | {
            "reason": missing_evidence[0][0],
            "missing_evidence": [reason for reason, _ in missing_evidence],
            "message": "Kelly sizing requires " + " and ".join(label for _, label in missing_evidence) + ".",
        }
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
        exposure_limits=tuple(cap for cap in (
            open_remaining, provider_cap, daily_remaining, player_remaining, game_remaining,
        ) if cap is not None),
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


def suggestion_kelly_scenario(
    *, dashboard: dict, strategy: dict, payout: dict, props: list[dict],
    blocked: bool, daily_paid_stake: float, daily_realized_profit: float,
    pending_entries: list[dict],
    lockdown_preview: bool = False,
) -> dict:
    """Read-only standard-card what-if; never substitutes for verified paid sizing."""
    budget = entry_kelly_preview(
        dashboard=dashboard, strategy=strategy, payout={}, provider_evidence={},
        probability_verified=False, paid_allowed=False, paper=False,
        daily_paid_stake=daily_paid_stake, daily_realized_profit=daily_realized_profit,
        overlapping_paid_stakes=overlapping_stakes(props, pending_entries),
    )
    scenario = {"stake": None, "available_bankroll": budget["available_bankroll"],
                "kelly_fraction": 0.25, "hypothetical": True}
    if (blocked and not lockdown_preview) or strategy.get("paper_first") or budget["reason"] == "paper_only":
        return scenario | {"message": "Kelly sizing withheld by card or bankroll safeguards."}
    if budget["reason"] == "daily_loss_limit":
        return scenario | {"message": budget["message"]}
    available = Decimal(str(budget["available_bankroll"]))
    cap = available * min(Decimal(".02"), Decimal(str(strategy["max_wager_pct"])) / 100)
    for key in ("remaining_open_exposure", "remaining_daily_stake", "remaining_player_stake", "remaining_game_stake"):
        if budget[key] is not None:
            cap = min(cap, Decimal(str(budget[key])))
    try:
        p = Decimal(str(payout["all_hit_probability"])) / 100
        if not p.is_finite() or not 0 < p < 1:
            raise ValueError
    except (InvalidOperation, KeyError, ValueError, TypeError):
        return scenario | {"message": "A complete-card probability is unavailable."}
    if len(props) >= 2 and payout.get("platform") == "PrizePicks" and payout.get("payout_type") == "standard":
        scenario["payout_input"] = {"all_hit_probability": float(p), "stake_cap": float(cap),
                                    "reserved_bankroll": budget["reserved_bankroll"],
                                    **({"lockdown": True} if lockdown_preview else {})}
    if blocked or lockdown_preview:
        return scenario | {"message": "Loss Protection Lockdown is active. Only a read-only payout preview is available."}
    if (
        len(props) < 2 or payout.get("payout_type") != "standard"
        or payout.get("platform") not in {"PrizePicks", "Underdog"}
        or any(
            p.get("line_offer_type", "standard") != "standard"
            or any(p.get(flag) for flag in ("adjusted_line", "adjusted_odds", "is_premium_line", "is_discounted_line"))
            for p in props
        )
    ):
        return scenario | {"message": "This card needs its exact payout before Kelly can be estimated."}
    if budget["available_bankroll"] <= 0:
        return scenario | {"message": "No available bankroll for Kelly sizing."}
    try:
        multiplier = Decimal(str(payout["payouts"][str(len(props))]))
        if not multiplier.is_finite() or multiplier <= 1:
            raise ValueError
        if any(str(wins) != str(len(props)) and float(value) > 0 for wins, value in payout["payouts"].items()):
            raise ValueError
        edge = multiplier * p - 1
        amount = max(Decimal(0), min(cap, available * Decimal(".25") * edge / (multiplier - 1)))
        cents = int(amount * 100) / 100
    except (InvalidOperation, KeyError, ValueError, TypeError):
        return scenario | {"message": "A complete-card probability and applicable payout are unavailable."}
    details = {"assumed_multiplier": float(multiplier), "modeled_probability": float(p * 100)}
    if cents == 0:
        return scenario | details | {"stake": 0.0, "message": (
            "No positive edge at the assumed payout." if edge <= 0
            else "No stake is available within the bankroll and exposure limits."
        )}
    return scenario | details | {"stake": cents, "message": (
        "Uses the modeled all-hit probability and assumed base payout; excludes refunds and reduced cards. "
        "Verify the actual payout in Entry Builder. This is not paid clearance."
    )}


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
