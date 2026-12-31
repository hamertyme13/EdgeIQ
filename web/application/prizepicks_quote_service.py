"""Read-only inventory of PrizePicks payout quote provenance."""

import json
from collections import Counter, defaultdict
from datetime import UTC, datetime
from decimal import Decimal
from math import isfinite
from statistics import median

from sqlalchemy import select

from repository.database import SessionLocal
from repository.models.entry_model import EntryModel
from repository.models.entry_prop_model import EntryPropModel
from services.offer_snapshot import parsed_utc
from utils.entity_normalization import canonical_matchup_key, canonical_person_key
from utils.stat_normalization import canonical_stat_label


def _object(value):
    try:
        value = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _entered_schedule(audit):
    quote = _object(audit.get("prizepicks_payout_quote"))
    if quote.get("schema_version") == 1 and quote.get("source") == "user_entered_payout":
        return _object(quote.get("payouts_by_win_count"))
    payout = _object(audit.get("payout_analysis"))
    evidence = _object(_object(audit.get("kelly_evidence")).get("payout"))
    if payout.get("source") == "user_entered_payout":
        return _object(payout.get("payouts"))
    if evidence.get("source") == "user_entered_payout" and evidence.get("capture_method") == "user_entered":
        return _object(evidence.get("payouts_by_win_count"))
    return {}


def quote_origin(audit_snapshot, payout_snapshot):
    audit = _object(audit_snapshot)
    evidence = _object(_object(audit.get("kelly_evidence")).get("payout"))
    payout = _object(audit.get("payout_analysis"))
    stored = _object(payout_snapshot)
    if _entered_schedule(audit) or payout.get("source") == "user_entered_payout" or (
        evidence.get("source") == "user_entered_payout" and evidence.get("capture_method") == "user_entered"
    ):
        schedule = _entered_schedule(audit)
        if schedule and all(
            isinstance(key, str) and key.isascii() and key.isdecimal()
            and type(value) in (int, float) and isfinite(value) and value >= 0
            for key, value in schedule.items()
        ) and any(value > 1 for value in schedule.values()):
            return "explicit_user_entered_schedule"
        return "invalid_or_missing_entered_schedule"
    sources = {payout.get("source"), stored.get("source")}
    if "exact_offer_snapshot" in sources:
        return "legacy_exact_label_unverified"
    if "user_entered_multiplier" in sources:
        return "multiplier_without_quote_provenance"
    if "official_base_schedule" in sources:
        return "base_or_scaled_schedule"
    return "missing_quote_provenance"


def _card_group(props, promotion):
    legs = []
    games: Counter[tuple[str, str, str]] = Counter()
    sports: Counter[str] = Counter()
    offer_types: Counter[str] = Counter()
    for prop in props:
        sport = str(prop.get("sport") or "").strip().upper()
        game = canonical_matchup_key(prop.get("game"))
        start = parsed_utc(prop.get("game_time"))
        offer = str(prop.get("line_offer_type") or "").lower()
        player = canonical_person_key(prop.get("player"))
        stat = canonical_stat_label(prop.get("stat"))
        direction = str(prop.get("direction") or "").lower()
        line = prop.get("line")
        if (not sport or "@" not in game or not start or not player or not stat
                or direction not in {"over", "under"} or type(line) not in (int, float) or not isfinite(line)
                or offer not in {"standard", "goblin", "demon", "discounted", "premium"}
                or (prop.get("adjusted_line") and offer == "standard")):
            return None
        game_key = (sport, game, start.isoformat())
        games[game_key] += 1
        sports[sport] += 1
        offer_types[offer] += 1
        legs.append((*game_key, player, stat, direction, line, offer))
    return (len(legs), promotion, tuple(sorted(sports.items())), tuple(sorted(offer_types.items())),
            tuple(sorted(games.values(), reverse=True))), tuple(sorted(legs))


def compare_flex_quotes(snapshots, *, draft=None):
    groups = defaultdict(list)
    skips: Counter[str] = Counter()
    seen = set()
    for snapshot in snapshots:
        audit = _object(snapshot)
        props = audit.get("props") or []
        schedule = _entered_schedule(audit)
        if (not 2 <= len(props) <= 6 or not schedule
                or any(key not in {str(n) for n in range(len(props) + 1)} for key in schedule)
                or schedule.get(str(len(props)), 0) <= 1):
            skips["missing_card_or_all_hit_payout"] += 1
            continue
        promotion = _object(audit.get("prizepicks_payout_quote")).get("promotion")
        promotion = promotion if promotion in ("none", "applied") else "unknown"
        card = _card_group(props, promotion)
        if card is None:
            skips["missing_or_ambiguous_leg_metadata"] += 1
            continue
        key, identity = card
        if draft and (key != draft[0] or identity == draft[1]):
            continue
        if identity in seen:
            skips["duplicate_card"] += 1
            continue
        seen.add(identity)
        groups[key].append(schedule)
    rows = []
    for (size, promotion, sports, offer_types, overlap), schedules in sorted(groups.items()):
        tiers = defaultdict(list)
        for schedule in schedules:
            for wins, multiplier in schedule.items():
                tiers[wins].append(multiplier)
        rows.append({
            "legs": size, "sports": dict(sports), "offer_types": dict(offer_types),
            "legs_per_game": overlap, "promotion": promotion, "sample_count": len(schedules),
            "payouts_by_wins": {
                wins: {"samples": len(values), "min": min(values), "median": median(values), "max": max(values)}
                for wins, values in sorted(tiers.items())
            },
        })
    return {"groups": rows, "excluded": dict(skips),
            "note": "Exploratory only. Promotion status may be unknown; missing tiers are not zeros."}


def audit():
    totals: Counter[str] = Counter()
    by_format: dict[str, Counter[str]] = {}
    flex_quotes = []
    query = select(EntryModel.payout_type, EntryModel.audit_snapshot, EntryModel.payout_table_snapshot).where(
        EntryModel.platform == "PrizePicks", EntryModel.entry_mode == "real",
        EntryModel.wager > 0, EntryModel.placed_at.is_not(None), EntryModel.status.in_(("Pending", "Settled")),
    ).order_by(EntryModel.placed_at, EntryModel.id)
    with SessionLocal() as session:
        for payout_type, snapshot, table in session.execute(query.execution_options(yield_per=250)):
            origin = quote_origin(snapshot, table)
            totals[origin] += 1
            by_format.setdefault(payout_type, Counter())[origin] += 1
            if payout_type == "flex" and origin == "explicit_user_entered_schedule":
                flex_quotes.append(snapshot)
    return {"paid_cards_reviewed": sum(totals.values()), "by_provenance": totals, "by_format": by_format,
            "flex_comparables": compare_flex_quotes(flex_quotes),
            "note": "User-entered schedules are not independently verified provider quotes."}


def payout_history(props, *, payout_type, promotion):
    minimum = 5
    empty = {"status": "insufficient", "sample_count": 0, "minimum_samples": minimum,
             "payouts_by_wins": {}, "provider_verified": False}
    if not 2 <= len(props) <= 6 or promotion not in {"none", "applied"}:
        return empty
    draft = _card_group(props, promotion)
    if draft is None:
        return empty
    query = select(EntryModel.audit_snapshot, EntryModel.payout_table_snapshot).where(
        EntryModel.platform == "PrizePicks", EntryModel.entry_mode == "real",
        EntryModel.payout_type == payout_type, EntryModel.wager > 0,
        EntryModel.placed_at.is_not(None), EntryModel.status.in_(("Pending", "Settled")),
    ).order_by(EntryModel.placed_at.desc(), EntryModel.id.desc()).limit(500)
    with SessionLocal() as session:
        snapshots = [snapshot for snapshot, table in session.execute(query)
                     if quote_origin(snapshot, table) == "explicit_user_entered_schedule"]
    groups = compare_flex_quotes(snapshots, draft=draft)["groups"]
    if not groups:
        return empty
    group = groups[0]
    tiers = {wins: tier for wins, tier in group["payouts_by_wins"].items() if tier["samples"] >= minimum}
    return empty | {
        "status": "estimated" if tiers else "insufficient",
        "sample_count": group["sample_count"], "payouts_by_wins": tiers,
    }


def confirm_legacy_power_quote(entry_id: int, multiplier: Decimal, promotion: str) -> dict:
    """Attach a user attestation only; leave all entry economics untouched."""
    if not multiplier.is_finite() or multiplier <= 1 or promotion not in {"unknown", "none", "applied"}:
        raise ValueError("Enter a finite multiplier above 1 and a valid promotion status.")
    with SessionLocal.begin() as session:
        entry = session.scalar(select(EntryModel).where(EntryModel.id == entry_id).with_for_update())
        if (entry is None or entry.platform != "PrizePicks" or entry.payout_type != "standard"
                or entry.entry_mode != "real" or not entry.wager or entry.wager <= 0
                or not entry.placed_at or entry.status not in {"Pending", "Settled"}):
            raise ValueError("That entry is not a recorded paid PrizePicks Power Play.")
        if multiplier != Decimal(str(entry.multiplier)):
            raise ValueError("The confirmed multiplier must match the multiplier saved in the ledger.")
        audit = _object(entry.audit_snapshot)
        existing = audit.get("prizepicks_payout_quote")
        if existing:
            quote = _object(existing)
            payouts = _object(quote.get("payouts_by_win_count"))
            if (quote.get("capture_method") == "legacy_user_confirmation"
                    and quote.get("promotion") == promotion
                    and len(payouts) == 1 and multiplier == Decimal(str(next(iter(payouts.values()))))):
                return {"entry_id": entry_id, "status": "already_confirmed"}
            raise ValueError("This entry already has a payout quote; it was not overwritten.")
        if quote_origin(audit, entry.payout_table_snapshot) == "explicit_user_entered_schedule":
            raise ValueError("This entry already has a user-entered payout schedule.")
        if entry.audit_snapshot and not audit and entry.audit_snapshot.strip() != "{}":
            raise ValueError("The existing audit record could not be read; it was not overwritten.")
        count = len(session.scalars(select(EntryPropModel.id).where(EntryPropModel.entry_id == entry_id)).all())
        if not 2 <= count <= 6:
            raise ValueError("This entry does not have a supported Power Play leg count.")
        audit["prizepicks_payout_quote"] = {
            "schema_version": 1,
            "source": "user_entered_payout",
            "capture_method": "legacy_user_confirmation",
            "provider_verified": False,
            "recorded_at": datetime.now(UTC).isoformat(),
            "promotion": promotion,
            "format": "standard",
            "payouts_by_win_count": {str(count): float(multiplier)},
        }
        entry.audit_snapshot = json.dumps(audit)  # type: ignore[assignment]
    return {"entry_id": entry_id, "status": "confirmed", "provider_verified": False}
