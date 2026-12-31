from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from analytics.outcome_learning import verified_prop
from config import STARTING_BANKROLL
from repository.bet_repository import BetRepository
from repository.repositories.bankroll_transaction_repository import BankrollTransactionRepository
from repository.repositories.entry_repository import EntryRepository
from repository.repositories.settings_repository import SettingsRepository


def get_starting_bankroll() -> float:
    """Read bankroll from DB, falling back to config/env default."""
    stored = SettingsRepository.get("starting_bankroll")
    if stored:
        try:
            return float(stored)
        except ValueError:
            pass
    return STARTING_BANKROLL


def set_starting_bankroll(amount: float) -> None:
    SettingsRepository.set("starting_bankroll", str(amount))


def get_dashboard(starting_bankroll: float | None = None) -> dict:

    if starting_bankroll is None:
        starting_bankroll = get_starting_bankroll()

    # Results uses each ledger for totals, timeline, and monthly reporting.
    # Load each once so a full history is not repeatedly hydrated per request.
    bet_repository = BetRepository()
    bets = bet_repository.get_all()
    entries = EntryRepository.all()
    stats = bet_repository.dashboard_stats(bets)
    entry_stats = EntryRepository.financial_stats(entries)
    bankroll_transactions = BankrollTransactionRepository.summary()

    stats["wins"] += entry_stats["wins"]
    stats["losses"] += entry_stats["losses"]
    stats["pushes"] += entry_stats["pushes"]
    stats["profit"] = round(stats["profit"] + entry_stats["profit"], 2)
    stats["wagered"] = round(stats["wagered"] + entry_stats["wagered"], 2)
    stats["roi"] = round((stats["profit"] / stats["wagered"] * 100) if stats["wagered"] else 0.0, 2)
    stats["pending_entry_exposure"] = entry_stats["pending_exposure"]
    stats["entries"] = entry_stats
    stats["paper"] = entry_stats.get("paper", {})
    stats["recommendation_accuracy"] = entry_stats.get("recommendation_accuracy", {})
    stats["by_sport"] = _merge_performance_groups(
        stats.get("by_sport", {}),
        entry_stats.get("by_sport", {}),
    )
    stats["by_stat"] = _merge_performance_groups(
        stats.get("by_stat", {}),
        entry_stats.get("by_stat", {}),
    )
    stats["by_platform"] = _merge_performance_groups(
        stats.get("by_platform", {}),
        entry_stats.get("by_platform", {}),
    )
    stats["by_platform"] = _display_groups(
        stats["by_platform"],
        hidden={"test", "smoke"},
    )
    stats["by_stat"] = _display_groups(stats["by_stat"])
    stats["entry_platform_profitability"] = entry_stats.get("platform_profitability", [])
    timeline_stats = _combined_timeline_stats(bets, entries)
    stats.update(timeline_stats)
    stats["monthly_profit"] = monthly_profit_log(bets, entries)
    stats["monthly_entry_outcomes"] = monthly_entry_outcomes(entries)
    stats["monthly_performance"] = monthly_dashboard_performance(bets, entries)
    stats["bankroll_transactions"] = bankroll_transactions
    stats["performance_insights"] = _performance_insights(stats)

    current_bankroll = (
       starting_bankroll
       + bankroll_transactions["net"]
       + stats["profit"]
       - entry_stats["pending_exposure"]
   )

    stats["bankroll"] = current_bankroll
    stats["record"] = (
          f"{stats['wins']}-{stats['losses']}"
    )
    stats["starting_bankroll"] = starting_bankroll

    return stats


def monthly_entry_outcomes(entries: list[dict]) -> dict:
    """Group saved cards and leg appearances by placement month in Eastern time."""
    months: dict[str, dict] = {}
    for entry in entries:
        status = entry.get("status")
        if status not in {"Pending", "Settled"}:
            continue
        month = _month_key(entry.get("placed_at") or entry.get("created_at"))
        if not month:
            continue
        row = months.setdefault(month, {"month": month, "label": _month_label(month)})
        mode = "paper" if str(entry.get("entry_mode") or "").lower() == "paper" else "paid"
        cohort = row.setdefault(mode, {kind: dict.fromkeys(("wins", "losses", "neutral", "unresolved"), 0)
                                      for kind in ("cards", "legs")})
        props = entry.get("props") or []
        result = entry.get("result")
        leg_results = [prop.get("final_result") for prop in props]
        conflicts = (result == "Loss" and all(leg == "Win" for leg in leg_results)) or (
            result == "Win" and entry.get("payout_type") != "flex" and "Loss" in leg_results
        )
        verified_card = status == "Settled" and props and not conflicts and all(verified_prop(prop) for prop in props)
        outcomes = {"Win": "wins", "Loss": "losses", "Push": "neutral", "DNP": "neutral"}
        cohort["cards"][outcomes.get(result, "unresolved") if verified_card else "unresolved"] += 1
        for prop in props:
            cohort["legs"][outcomes[prop["final_result"]] if verified_prop(prop) else "unresolved"] += 1
    return {"months": [months[key] for key in sorted(months, reverse=True)], "leg_reference_pct": 50}


def monthly_dashboard_performance(bets: list, entries: list[dict], month: str | None = None) -> dict:
    period = month or _current_month_key()
    settled_bets = [
        bet for bet in bets
        if bet.result in {"Win", "Loss", "Push"}
        and str(getattr(bet, "entry_mode", "real") or "real").lower() != "paper"
        and _month_key(getattr(bet, "created_at", None)) == period
    ]
    month_entries = [
        entry for entry in entries
        if entry.get("status") in {"Pending", "Settled"}
        and _month_key(
            (entry.get("settled_at") if entry.get("status") == "Settled" else entry.get("placed_at"))
            or entry.get("placed_at") or entry.get("created_at")
        ) == period
    ]
    settled_entries = [
        entry for entry in month_entries
        if entry.get("status") == "Settled"
        and str(entry.get("entry_mode") or "real").lower() != "paper"
        and entry.get("result") in {"Win", "Loss", "Push"}
    ]
    entry_stats = EntryRepository.financial_stats(month_entries)
    placed_this_month = [
        entry for entry in entries
        if entry.get("status") in {"Pending", "Settled"}
        and _month_key(entry.get("placed_at") or entry.get("created_at")) == period
    ]
    placed_accuracy = EntryRepository._recommendation_accuracy(placed_this_month)
    wins = sum(bet.result == "Win" for bet in settled_bets) + entry_stats["wins"]
    losses = sum(bet.result == "Loss" for bet in settled_bets) + entry_stats["losses"]
    pushes = sum(bet.result == "Push" for bet in settled_bets) + entry_stats["pushes"]
    profit = sum(float(bet.profit or 0) for bet in settled_bets) + sum(
        float(entry.get("profit") or 0) for entry in settled_entries
    )
    wagered = sum(float(bet.wager or 0) for bet in settled_bets) + sum(
        float(entry.get("wager") or 0) for entry in settled_entries
    )
    timeline = _combined_timeline_stats(settled_bets, month_entries)
    return {
        "month": period,
        "label": _month_label(period),
        "record": f"{wins}-{losses}",
        "wins": wins,
        "losses": losses,
        "pushes": pushes,
        "profit": round(profit, 2),
        "wagered": round(wagered, 2),
        "roi": round(profit / wagered * 100, 2) if wagered else 0.0,
        "paper": entry_stats.get("paper", {}),
        "recommendation_accuracy": {
            **entry_stats.get("recommendation_accuracy", {}),
            "standard_lines": placed_accuracy["standard_lines"],
            **{key: placed_accuracy[key] for key in (
                "high_edgeiq_score", "high_score_by_version", "high_score_out_of_scale",
                "recommendations", "calibration_samples", "builder_cards", "reviewed_high_recommendations",
                "reviewed_high_samples", "recommendation_standard_lines", "sample_standard_lines",
                "recommendation_outcomes",
            )},
        },
        "current_streak": timeline["current_streak"],
        "max_drawdown": timeline["max_drawdown"],
    }


def _combined_timeline_stats(bets: list, entries: list[dict]) -> dict:
    decisions = [
        {
            "result": bet.result,
            "profit": float(bet.profit or 0.0),
            "occurred_at": getattr(bet, "created_at", None),
            "order": index,
        }
        for index, bet in enumerate(bets)
        if bet.result in {"Win", "Loss", "Push"}
        and str(getattr(bet, "entry_mode", "real") or "real").lower() != "paper"
    ]
    offset = len(decisions)
    decisions.extend(
        {
            "result": entry.get("result"),
            "profit": float(entry.get("profit") or 0.0),
            "occurred_at": entry.get("settled_at") or entry.get("placed_at") or entry.get("created_at"),
            "order": offset + index,
        }
        for index, entry in enumerate(entries)
        if entry.get("status") == "Settled"
        and entry.get("result") in {"Win", "Loss", "Push"}
        and str(entry.get("entry_mode") or "real").lower() != "paper"
    )
    decisions.sort(key=lambda row: (_dashboard_datetime(row["occurred_at"]), int(row["order"])))

    current = best = worst = 0
    peak = drawdown = cumulative = 0.0
    curve = []
    for decision in decisions:
        result = decision["result"]
        if result == "Push":
            current = 0
        elif result == "Win":
            current = current + 1 if current >= 0 else 1
        else:
            current = current - 1 if current <= 0 else -1
        best = max(best, current)
        worst = min(worst, current)

        cumulative += float(decision["profit"])
        peak = max(peak, cumulative)
        drawdown = max(drawdown, peak - cumulative)
        curve.append(round(cumulative, 2))

    return {
        "current_streak": current,
        "best_streak": best,
        "worst_streak": worst,
        "max_drawdown": round(drawdown, 2),
        "bankroll_curve": curve,
        "performance_timeline_count": len(decisions),
    }


def _dashboard_datetime(value: object) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value or "").strip()
        if not text:
            return datetime.min.replace(tzinfo=UTC)
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return datetime.min.replace(tzinfo=UTC)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _display_groups(groups: dict, hidden: set[str] | None = None) -> dict:
    hidden_names = {name.lower() for name in (hidden or set())}
    displayed = {}
    for name, values in groups.items():
        normalized = str(name or "").strip()
        if normalized.lower() in hidden_names:
            continue
        label = "Unspecified" if normalized.lower() in {"", "unknown", "unavailable"} else normalized
        displayed[label] = values
    return displayed


def monthly_profit_log(bets: list | None = None, entries: list[dict] | None = None) -> dict:
    months: dict[str, dict] = {}
    if bets is None:
        bets = BetRepository().get_all()
    if entries is None:
        entries = EntryRepository.all()
    for bet in bets:
        if bet.result not in {"Win", "Loss", "Push"}:
            continue
        if str(getattr(bet, "entry_mode", "real") or "real").lower() == "paper":
            continue
        month_key = _month_key(getattr(bet, "created_at", None))
        if not month_key:
            continue
        row = _month_row(months, month_key)
        row["profit"] += float(bet.profit or 0.0)
        row["wagered"] += float(bet.wager or 0.0)
        row["bets"] += 1
        _count_result(row, bet.result)

    for entry in entries:
        if entry.get("entry_mode") == "paper":
            continue
        if entry.get("status") != "Settled" or entry.get("result") not in {"Win", "Loss", "Push"}:
            continue
        month_key = _month_key(entry.get("settled_at") or entry.get("placed_at") or entry.get("created_at"))
        if not month_key:
            continue
        row = _month_row(months, month_key)
        row["profit"] += float(entry.get("profit") or 0.0)
        row["wagered"] += float(entry.get("wager") or 0.0)
        row["entries"] += 1
        _count_result(row, entry.get("result", ""))

    rows = []
    running = 0.0
    for key in sorted(months):
        row = months[key]
        decisions = row["wins"] + row["losses"]
        running += row["profit"]
        row["profit"] = round(row["profit"], 2)
        row["wagered"] = round(row["wagered"], 2)
        row["roi"] = round((row["profit"] / row["wagered"] * 100) if row["wagered"] else 0.0, 2)
        row["win_pct"] = round((row["wins"] / decisions * 100) if decisions else 0.0, 1)
        row["tracked"] = row["bets"] + row["entries"]
        row["cumulative_profit"] = round(running, 2)
        rows.append(row)

    current_key = _current_month_key()
    current = months.get(current_key) or _month_row({}, current_key)
    if current not in rows:
        current = {**current}
        decisions = current["wins"] + current["losses"]
        current["profit"] = round(current["profit"], 2)
        current["wagered"] = round(current["wagered"], 2)
        current["roi"] = round((current["profit"] / current["wagered"] * 100) if current["wagered"] else 0.0, 2)
        current["win_pct"] = round((current["wins"] / decisions * 100) if decisions else 0.0, 1)
        current["tracked"] = current["bets"] + current["entries"]
        current["cumulative_profit"] = round(sum(row["profit"] for row in rows), 2)

    return {
        "current_month": current,
        "months": list(reversed(rows)),
    }


def _month_row(months: dict[str, dict], key: str) -> dict:
    return months.setdefault(key, {
        "month": key,
        "label": _month_label(key),
        "profit": 0.0,
        "wagered": 0.0,
        "roi": 0.0,
        "win_pct": 0.0,
        "wins": 0,
        "losses": 0,
        "pushes": 0,
        "bets": 0,
        "entries": 0,
        "tracked": 0,
        "cumulative_profit": 0.0,
    })


def _count_result(row: dict, result: str) -> None:
    if result == "Win":
        row["wins"] += 1
    elif result == "Loss":
        row["losses"] += 1
    elif result == "Push":
        row["pushes"] += 1


def _month_key(value) -> str:
    if value is None:
        return ""
    parsed = _dashboard_datetime(value)
    if parsed.year == 1:
        return ""
    return parsed.astimezone(ZoneInfo("America/New_York")).strftime("%Y-%m")


def _current_month_key() -> str:
    return datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m")


def _month_label(key: str) -> str:
    from datetime import datetime

    try:
        return datetime.strptime(key, "%Y-%m").strftime("%B %Y")
    except ValueError:
        return key


def _merge_performance_groups(bet_groups: dict, entry_groups: dict) -> dict:
    merged: dict[str, dict] = {}
    for source, count_key in ((bet_groups, "bets"), (entry_groups, "entries")):
        for platform, stats in (source or {}).items():
            group = merged.setdefault(
                platform,
                {"bets": 0, "entries": 0, "tracked": 0, "wins": 0, "losses": 0, "pushes": 0, "profit": 0.0, "wagered": 0.0},
            )
            group[count_key] += stats.get(count_key, stats.get("bets", stats.get("entries", 0)))
            group["wins"] += stats.get("wins", 0)
            group["losses"] += stats.get("losses", 0)
            group["pushes"] += stats.get("pushes", 0)
            group["profit"] += stats.get("profit", 0.0)
            group["wagered"] += stats.get("wagered", 0.0)

    for group in merged.values():
        decisions = group["wins"] + group["losses"]
        group["tracked"] = group.get("bets", 0) + group.get("entries", 0)
        group["profit"] = round(group["profit"], 2)
        group["wagered"] = round(group["wagered"], 2)
        group["roi"] = round((group["profit"] / group["wagered"] * 100) if group["wagered"] else 0.0, 2)
        group["win_pct"] = round((group["wins"] / decisions * 100) if decisions else 0.0, 1)
    return dict(sorted(merged.items(), key=lambda item: item[1]["profit"], reverse=True))


def _performance_insights(stats: dict) -> list[dict]:
    insights = []
    sport_rows = _rank_group(stats.get("by_sport", {}))
    platform_rows = _rank_group(stats.get("by_platform", {}))
    stat_rows = _rank_group(stats.get("by_stat", {}))

    best_sport = next(
        (row for row in sport_rows if row.get("decisions", 0) >= 5 and row.get("profit", 0.0) > 0 and row.get("win_pct", 0.0) >= 50),
        None,
    )
    worst_sport = _last_with_decisions(sport_rows, minimum=5)
    best_platform = _first_with_decisions(platform_rows, minimum=5)
    weakest_stat = _last_with_decisions(stat_rows, minimum=8)

    if best_sport:
        insights.append({
            "title": f"Lean into {best_sport['name']}",
            "summary": (
                f"{best_sport['name']} is your strongest sport: "
                f"{best_sport['win_pct']}% win rate, {best_sport['profit']:+.2f} profit, {best_sport['decisions']} decisions."
            ),
            "tone": "positive" if best_sport["profit"] >= 0 else "neutral",
        })
    if worst_sport and (not best_sport or worst_sport["name"] != best_sport["name"]):
        insights.append({
            "title": f"Tighten {worst_sport['name']} filters",
            "summary": (
                f"{worst_sport['name']} is lagging: {worst_sport['win_pct']}% win rate and "
                f"{worst_sport['profit']:+.2f} profit. Raise confidence or edge minimums there."
            ),
            "tone": "warning",
        })
    if best_platform:
        profitable = best_platform["profit"] > 0
        insights.append({
            "title": (
                f"Best platform: {best_platform['name']}"
                if profitable
                else "No profitable platform yet"
            ),
            "summary": (
                f"{best_platform['name']} currently has the least-negative tracked result at "
                f"{best_platform['profit']:+.2f} profit and {best_platform['roi']}% ROI. "
                "Keep paid sizing conservative until a platform turns profitable."
                if not profitable
                else (
                    f"{best_platform['name']} leads platform profitability with "
                    f"{best_platform['profit']:+.2f} profit and {best_platform['roi']}% ROI."
                )
            ),
            "tone": "positive" if profitable else "warning",
        })
    if weakest_stat:
        insights.append({
            "title": f"Review {weakest_stat['name']} props",
            "summary": (
                f"{weakest_stat['name']} has {weakest_stat['win_pct']}% win rate. "
                "Use this to prune markets where the model has not proven itself yet."
            ),
            "tone": "warning" if weakest_stat["win_pct"] < 50 else "neutral",
        })

    if not insights:
        insights.append({
            "title": "Build your sample",
            "summary": "Settle more entries and import history to unlock sharper sport, platform, and stat recommendations.",
            "tone": "neutral",
        })
    return insights[:4]


def _rank_group(group: dict) -> list[dict]:
    rows = []
    for name, stats in (group or {}).items():
        if str(name or "").strip().lower() in {"", "unknown", "unavailable", "test", "smoke"}:
            continue
        decisions = stats.get("wins", 0) + stats.get("losses", 0)
        rows.append({"name": name, "decisions": decisions, **stats})
    rows.sort(key=lambda row: (row.get("profit", 0.0), row.get("win_pct", 0.0), row["decisions"]), reverse=True)
    return rows


def _first_with_decisions(rows: list[dict], minimum: int = 1) -> dict | None:
    return next((row for row in rows if row.get("decisions", 0) >= minimum), None)


def _last_with_decisions(rows: list[dict], minimum: int = 1) -> dict | None:
    candidates = [row for row in rows if row.get("decisions", 0) >= minimum]
    if not candidates:
        return None
    candidates.sort(key=lambda row: (row.get("profit", 0.0), row.get("win_pct", 0.0)))
    return candidates[0]
