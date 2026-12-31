"""Sequential paper experiments and user-reported Underdog streak tracking."""

import json
import os
from collections import Counter
from contextlib import contextmanager
from datetime import UTC, datetime, time, timedelta
from itertools import combinations
from math import isfinite
from typing import cast
from uuid import uuid4
from zoneinfo import ZoneInfo

from sqlalchemy import select

from analytics.linked_offer_evaluation import VERIFIED_FINAL_SOURCES
from repository.database import SessionLocal
from repository.models.board_offer_observation_model import BoardOfferObservationModel as Board
from repository.models.provider_offer_snapshot_model import ProviderOfferSnapshotModel as Offer
from repository.models.streak_model import StreakModel
from repository.repositories.final_stats_repository import FinalStatsRepository
from services.offer_snapshot import parsed_utc
from services.operation_lock import named_database_operation_lock
from utils.entity_normalization import canonical_matchup_key, canonical_person_key
from utils.stat_normalization import canonical_stat_label

EASTERN = ZoneInfo("America/New_York")
ACTIVE = ("pending", "ready")
PAPER_TARGET = 10
UNDERDOG_TARGET = 11
NBA_TEAM_ALIASES = {"GS": "GSW", "NO": "NOP", "NY": "NYK", "SA": "SAS", "UTAH": "UTA", "WSH": "WAS"}


class StreakError(ValueError):
    pass


def paper_streak_provider():
    return "PrizePicks" if os.getenv("EDGEIQ_PAPER_STREAK_PROVIDER", "").strip().casefold() == "prizepicks" else "Underdog"


@contextmanager
def write_streaks():
    with named_database_operation_lock("streak-tracker") as acquired:
        if not acquired:
            raise StreakError("A streak update is already running. Try again in a moment.")
        with SessionLocal.begin() as session:
            yield session


def eastern_day(now):
    return now.astimezone(EASTERN).date().isoformat()


def streak_payload(row, now):
    data = row.state
    hits = sum(leg["result"] == "Win" for leg in data["legs"])
    return {
        **data, "id": row.id, "slot": row.slot, "status": row.status, "hits": hits,
        "can_advance": row.status == "ready" and data["last_pick_day"] < eastern_day(now) and row.slot is None,
        "next_pick_count": max(1, 2 - hits),
        "can_cash_out": data["mode"] == "tracked" and row.status in ("ready", "complete") and hits >= 2,
    }


def list_streaks(now):
    with SessionLocal() as session:
        rows = session.scalars(select(StreakModel).where(StreakModel.status.in_(ACTIVE))
                               .order_by(StreakModel.created_day.desc(), StreakModel.id)).all()
        recent = session.scalars(select(StreakModel).where(~StreakModel.status.in_(ACTIVE))
                                 .order_by(StreakModel.created_day.desc(), StreakModel.id).limit(25)).all()
        return [streak_payload(row, now) for row in [*rows, *recent]]


def new_streak(session, mode, props, now, *, slot=None, wager=None):
    row = StreakModel(id=str(uuid4()), slot=slot, created_day=eastern_day(now), status="ready", state={
        "mode": mode, "target": PAPER_TARGET if mode == "paper" else UNDERDOG_TARGET,
        "legs": [], "last_pick_day": "", "wager": wager, "cash_out_amount": None,
    })
    append_picks(row, props, now)
    session.add(row)
    return row


def append_picks(row, props, now, *, already_placed=False):
    state = row.state
    hits = sum(leg["result"] == "Win" for leg in state["legs"])
    day = eastern_day(now)
    if row.status != "ready" or state["last_pick_day"] >= day:
        raise StreakError("Wait for the current picks to settle and for the next Eastern date.")
    needed = max(1, 2 - hits)
    if len(props) != needed:
        raise StreakError(f"Add exactly {needed} pick{'s' if needed != 1 else ''}.")
    players = set()
    games = set()
    used = {(leg["sport"], canonical_person_key(leg["player"]), leg["game_time"]) for leg in state["legs"]
            if leg["game_time"]}
    legs = []
    for prop in props:
        start = parsed_utc(prop.get("game_time"))
        if prop.get("game_time") and (start is None or eastern_day(start) != day or (start <= now and not already_placed)):
            message = ("The pick's game must match the date being recorded (Eastern)."
                       if already_placed else "Choose a pick from a game that starts later today (Eastern).")
            raise StreakError(message)
        person = canonical_person_key(prop["player"])
        game = canonical_matchup_key(prop.get("game"))
        if not person or person in players or (row.slot is not None and game and game in games):
            raise StreakError("Use distinct players. Automatic openers also use different games.")
        if start and (prop["sport"], person, start.isoformat()) in used:
            raise StreakError("This player and game already appear in the streak.")
        players.add(person)
        if game:
            games.add(game)
        legs.append({**prop, "game_time": start.isoformat() if start else "",
                     "day": day, "result": "Pending", "actual": None, "source": ""})
    row.state = {**state, "legs": [*state["legs"], *legs], "last_pick_day": day}
    row.status = "pending"


def record_result(row, index, result, *, actual=None, source, now=None):
    data = row.state
    legs = list(data["legs"])
    if row.status not in ("pending", "lost") or index >= len(legs) or legs[index]["result"] != "Pending":
        raise StreakError("This pick is not waiting for a result.")
    start = parsed_utc(legs[index].get("game_time"))
    if now and start and start >= now:
        raise StreakError("Record the result after the game has finished.")
    legs[index] = {**legs[index], "result": result, "actual": actual, "source": source}
    row.state = {**data, "legs": legs}
    if any(leg["result"] == "Loss" for leg in legs):
        row.status = "lost"
    elif any(leg["result"] == "Pending" for leg in legs):
        row.status = "pending"
    elif sum(leg["result"] == "Win" for leg in legs) >= data["target"]:
        row.status = "complete"
    else:
        row.status = "ready"


def record_cash_out(row, amount, now):
    if not streak_payload(row, now)["can_cash_out"]:
        raise StreakError("Cash-out can only be recorded at a settled Underdog milestone.")
    row.state = {**row.state, "cash_out_amount": amount, "closed_at": now.isoformat()}
    row.status = "cashed_out"


def import_tracked_openers(session, opening_day, props, wager, now):
    if opening_day.isoformat() >= eastern_day(now):
        raise StreakError("Use an opening date before today (Eastern).")

    def key(leg):
        return (canonical_person_key(leg["player"]), leg["sport"].upper(),
                canonical_stat_label(leg["stat"]), leg["direction"], leg["line"])

    opening_keys = {key(prop) for prop in props[:2]}
    existing = session.scalars(select(StreakModel).where(
        StreakModel.slot.is_(None), StreakModel.created_day == opening_day.isoformat(),
    )).all()
    matches = [row for row in existing if row.state["mode"] == "tracked"
               and {key(leg) for leg in row.state["legs"][:2]} == opening_keys]
    if matches:
        row = matches[0]
        legs = row.state["legs"]
        same_next = len(props) == 2 or (
            len(legs) >= 3 and key(legs[2]) == key(props[2]) and legs[2]["day"] == eastern_day(now)
        )
        if (len(matches) != 1 or row.state["wager"] != wager
                or not all(leg["result"] == "Win" for leg in legs[:2]) or not same_next):
            raise StreakError("These openers are already tracked. Use that streak to record results or add a pick.")
        return row

    opened_at = datetime.combine(opening_day, time.min, EASTERN)
    row = new_streak(session, "tracked", props[:2], opened_at, wager=wager)
    for index in range(2):
        record_result(row, index, "Win", source="user reported", now=now)
    if len(props) == 3:
        append_picks(row, props[2:], now, already_placed=True)
    return row


def _candidates(session, now):
    provider = paper_streak_provider()
    tomorrow = datetime.combine(now.astimezone(EASTERN).date() + timedelta(days=1), time.min, EASTERN)
    rows = session.execute(
        select(Board, Offer).join(Offer, Offer.snapshot_id == Board.offer_snapshot_id)
        .where(Offer.provider == provider, Board.provider == provider,
               Offer.expires_at > now.isoformat(), Offer.last_observed_at <= now.isoformat(),
               Offer.game_start > now.isoformat(), Offer.game_start < tomorrow.astimezone(UTC).isoformat(),
               Offer.offer_type == "standard", Offer.discounted.is_(False), Offer.premium.is_(False), Board.outcome == "",
               Board.eligibility_status.in_(("paid_eligible", "paper_only", "trackable")))
        .order_by(Board.probability.desc().nulls_last(), Board.id.desc()).limit(300)
    )
    seen = set()
    props = []
    for board, offer in rows:
        start, expires = parsed_utc(offer.game_start), parsed_utc(offer.expires_at)
        key = (board.sport, canonical_person_key(board.player))
        matchup = canonical_matchup_key(board.game)
        try:
            directions = json.loads(offer.allowed_directions)
        except (TypeError, ValueError):
            continue
        if (key in seen or not start or not expires or not now < start < tomorrow or expires <= now
                or "@" not in matchup or matchup != canonical_matchup_key(offer.game)
                or parsed_utc(board.scheduled_start) != start
                or not (offer.provider_event_id or (offer.provider_offer_id and offer.provider_player_id))
                or canonical_stat_label(board.stat) == "Game Winner" or board.line != offer.line
                or not board.player or not board.stat or board.direction not in ("Over", "Under")
                or not isinstance(directions, list) or board.direction not in directions):
            continue
        seen.add(key)
        props.append({
            "player": board.player, "sport": board.sport, "stat": board.stat, "line": board.line,
            "direction": board.direction, "game": board.game, "game_time": start.isoformat(),
            "team": board.team, "player_identity_id": board.player_identity_id,
            "provider_player_id": offer.provider_player_id, "platform": provider,
            "offer_snapshot_id": offer.snapshot_id, "confidence": (
                board.probability if board.probability is not None and 0 < board.probability <= 100 else None
            ),
        })
    return props


def _settle_paper(row, now):
    for index, leg in enumerate(row.state["legs"]):
        snapshot = leg.get("offer_snapshot_id")
        start = parsed_utc(leg.get("game_time"))
        if leg["result"] != "Pending" or not snapshot or not start or start + timedelta(hours=2) > now:
            continue
        final = FinalStatsRepository.find_result({**leg, "_excluded_sources": ["manual", "actual_provider"]})
        aliases = NBA_TEAM_ALIASES if leg["sport"] in ("NBA", "WNBA") else None
        game = canonical_matchup_key(leg["game"], aliases)
        if (not final or str(final.get("source") or "").lower() not in VERIFIED_FINAL_SOURCES
                or final.get("game_date") != eastern_day(start)
                or "@" not in game or canonical_matchup_key(final.get("game"), aliases) != game
                or canonical_person_key(leg["player"]) != canonical_person_key(final.get("player"))
                or (leg.get("player_identity_id") and final.get("player_identity_id") != leg["player_identity_id"])
                or final.get("status") not in ("played", "dnp")):
            continue
        actual = final.get("actual")
        if not isinstance(actual, (float, int)) or not isfinite(actual):
            continue
        result = ("Push" if final["status"] == "dnp" or actual == leg["line"] else
                  "Win" if (actual > leg["line"]) == (leg["direction"] == "Over") else "Loss")
        record_result(row, index, result, actual=actual, source=final["source"])


def _choose_picks(pool, count, reserve):
    game_counts = Counter(canonical_matchup_key(prop["game"]) for prop in pool)
    fallback = ()
    for pair in combinations(pool, count):
        games = {canonical_matchup_key(prop["game"]) for prop in pair}
        if len(games) != count:
            continue
        if not fallback:
            fallback = pair
        if len(game_counts) - sum(game_counts[game] == 1 for game in games) >= reserve:
            return pair
    return fallback


def run_paper_streaks(now=None):
    now = now or datetime.now(UTC)
    day = eastern_day(now)
    with write_streaks() as session:
        rows = [row for slot in (1, 2) if (row := session.scalars(
            select(StreakModel).where(StreakModel.slot == slot)
            .order_by(StreakModel.created_day.desc()).limit(1)
        ).first()) is not None]
        for row in rows:
            if row.status == "pending":
                _settle_paper(row, now)
        targets = {}
        for slot in (1, 2):
            current = next((row for row in rows if row.slot == slot and row.status in ACTIVE), None)
            if current is not None and current.status == "ready" and current.state["last_pick_day"] < day:
                targets[slot] = current
            elif current is None and not any(
                row.slot == slot and (row.created_day == day or row.state["last_pick_day"] == day) for row in rows
            ):
                targets[slot] = None
        occupied = {canonical_person_key(leg["player"]) for row in rows for leg in row.state["legs"]
                    if leg["day"] == day}
        used = {leg.get("offer_snapshot_id") for row in rows for leg in row.state["legs"]}
        candidates = _candidates(session, now) if targets else []
        created = advanced = 0
        for slot, current in targets.items():
            needed = streak_payload(current, now)["next_pick_count"] if current is not None else 2
            pool = [prop for prop in candidates if canonical_person_key(prop["player"]) not in occupied
                    and prop["offer_snapshot_id"] not in used]
            next_slot = targets.get(2)
            reserve = (streak_payload(next_slot, now)["next_pick_count"] if next_slot is not None else 2)
            picks = _choose_picks(pool, needed, reserve if slot == 1 and 2 in targets else 0)
            if not picks:
                continue
            if current is None:
                new_streak(session, "paper", picks, now, slot=slot)
                created += 1
            else:
                append_picks(current, picks, now)
                advanced += 1
            occupied.update(canonical_person_key(p["player"]) for p in picks)
        return {"created": created, "advanced": advanced, "waiting_for_offers": len(targets) - created - advanced}


def due_paper_entries(now=None):
    now = now or datetime.now(UTC)
    with SessionLocal() as session:
        rows = session.scalars(select(StreakModel).where(
            StreakModel.slot.is_not(None), StreakModel.status == "pending",
        )).all()
        props = [leg for row in rows for leg in cast(dict, row.state)["legs"]
                 if leg["result"] == "Pending" and leg.get("offer_snapshot_id")
                 and (start := parsed_utc(leg["game_time"])) and start + timedelta(hours=2) <= now]
        return [{"placed_at": now, "entry_mode": "paper_streak", "props": props}] if props else []
