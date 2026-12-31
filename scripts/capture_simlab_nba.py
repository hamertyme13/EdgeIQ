"""Export one prospective SimLab evidence batch without changing the ledger."""

import argparse
import json
from collections import Counter
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from sqlalchemy import case, func, select

from analytics.simlab_nba import NBA_COUNT_MARKETS
from analytics.simlab_nba_capture import (
    attach_box_score_usage,
    freeze_espn_final,
    freeze_offer,
    freeze_prizepicks_board,
    nba_opponent,
    offer_rejection,
)
from analytics.simlab_nba_market import capture_cached_quotes
from data.providers.espn import fetch_final_stats
from data.providers.prizepicks import fetch_projections
from repository.database import SessionLocal
from repository.models.board_offer_observation_model import BoardOfferObservationModel
from repository.models.provider_offer_snapshot_model import ProviderOfferSnapshotModel
from scripts.score_simlab_nba import read_capture
from scripts.validate_simlab_minutes import MODELS
from services.offer_snapshot import parsed_utc


def offer_query(
    captured_at: datetime, *, offer_ids: list[str] | None, limit: int,
    sample_recent: bool = False, diverse: bool = False,
):
    model = ProviderOfferSnapshotModel
    query = select(
        model.snapshot_id, model.provider, model.provider_offer_id, model.provider_player_id,
        model.provider_event_id, model.sport, model.stat, model.line, model.game_start,
        model.last_observed_at, model.expires_at, model.game, model.player_key,
    )
    if offer_ids:
        return query.where(model.snapshot_id.in_(offer_ids))
    query = query.where(model.sport == "NBA")
    recent_order = (model.last_observed_at.desc(), model.id.desc())
    if sample_recent:
        return query.order_by(*recent_order).limit(limit)
    timestamp = captured_at.isoformat()
    query = query.where(
        func.lower(model.stat).in_(NBA_COUNT_MARKETS),
        model.last_observed_at != "",
        model.last_observed_at <= timestamp,
        model.expires_at > timestamp,
        model.game_start > timestamp,
        model.provider_offer_id != "",
        model.provider_player_id != "",
        model.provider_event_id != "",
    )
    if not diverse:
        return query.order_by(*recent_order).limit(limit)
    ranked = query.add_columns(func.row_number().over(
        partition_by=(model.provider, model.provider_player_id, model.provider_event_id,
                      func.lower(model.stat)),
        order_by=(case((model.offer_type == "standard", 0), else_=1), *recent_order),
    ).label("line_rank")).subquery()
    balanced = select(ranked, func.row_number().over(
        partition_by=func.lower(ranked.c.stat),
        order_by=(ranked.c.last_observed_at.desc(), ranked.c.snapshot_id),
    ).label("market_rank")).where(ranked.c.line_rank == 1).subquery()
    return select(balanced).order_by(balanced.c.market_rank, balanced.c.stat).limit(limit)


def summarize_recent_offers(session, captured_at: datetime, limit: int) -> str:
    rows = session.execute(
        offer_query(captured_at, offer_ids=None, limit=limit, sample_recent=True)
    ).mappings().all()
    counts = Counter(offer_rejection(row, captured_at) or "passed validation" for row in rows)
    breakdown = ", ".join(f"{reason}: {count}" for reason, count in sorted(counts.items()))
    return f"Recent NBA snapshots sampled: {len(rows)}" + (f" ({breakdown})." if breakdown else ".")


def attach_pregame_opponents(session, records: list[dict], captured_at: datetime) -> None:
    if not records:
        return
    model = BoardOfferObservationModel
    by_snapshot = {row["snapshot_id"]: row for row in records}
    observations = session.execute(
        select(model.offer_snapshot_id, model.team).distinct().where(
            model.offer_snapshot_id.in_(by_snapshot),
            model.captured_at <= captured_at.astimezone(UTC).replace(tzinfo=None),
            model.team != "",
        )
    )
    candidates: dict[str, set[str]] = {}
    for snapshot_id, team in observations:
        candidates.setdefault(snapshot_id, set()).add(nba_opponent(by_snapshot[snapshot_id]["game"], team))
    for snapshot_id, opponents in candidates.items():
        if len(opponents) == 1 and "" not in opponents:
            by_snapshot[snapshot_id]["opponent"] = next(iter(opponents))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--final-date", type=date.fromisoformat, help="Last day of the ESPN finals batch (Eastern).")
    parser.add_argument("--final-days", type=int, default=1, help="Number of calendar days ending on --final-date.")
    parser.add_argument("--final-event-id", help="Capture only this ESPN event on --final-date.")
    mode.add_argument("--offer-id", action="append")
    mode.add_argument("--matched-offers", type=Path, help="Capture finals for a matched research cohort.")
    mode.add_argument("--cached-market-quotes", type=Path, help="Export cached sportsbook events for matched offers without network calls.")
    mode.add_argument("--frozen-forecasts", type=Path, action="append",
                      help="Capture finals for one or more frozen research cohorts.")
    mode.add_argument("--pregame", action="store_true", help="Discover fresh NBA offers in the local cache.")
    mode.add_argument("--live-prizepicks", action="store_true", help="Capture fresh standard NBA PrizePicks offers without using the database.")
    parser.add_argument("--diverse", action="store_true", help="Balance markets and prefer one standard line per player and game.")
    parser.add_argument("--limit", type=int, default=300, help="Maximum rows to inspect in pregame mode.")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.diverse and not args.pregame:
        parser.error("--diverse requires --pregame.")
    if not 1 <= args.final_days <= 15 or (args.final_days != 1 and not args.final_date):
        parser.error("--final-days requires --final-date and must be between 1 and 15.")
    if args.final_event_id is not None and (
        not args.final_date or args.final_days != 1 or not args.final_event_id.isascii()
        or not args.final_event_id.isdecimal()
    ):
        parser.error("--final-event-id requires one --final-date and a numeric ESPN event ID.")
    if args.final_date and args.final_date > datetime.now(ZoneInfo("America/New_York")).date():
        parser.error("--final-date cannot be in the future.")
    if not 1 <= args.limit <= 1000:
        parser.error("--limit must be between 1 and 1000.")
    if args.output.exists():
        parser.error("Choose a new output path. Existing captures are not overwritten.")
    if args.final_date:
        records, row_count = capture_finals(args.final_date, args.final_days, event_id=args.final_event_id)
    elif args.live_prizepicks:
        rows = fetch_projections()
        records = freeze_prizepicks_board(rows, datetime.now(UTC))[:args.limit]
        row_count = len(rows)
    elif args.cached_market_quotes:
        try:
            matched, _ = read_capture(args.cached_market_quotes)
            records = capture_cached_quotes(matched["records"], datetime.now(UTC))
        except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
            parser.exit(1, f"Could not capture cached market quotes: {exc}\n")
        if not records:
            parser.exit(1, "No recent cached sportsbook events matched the pregame cohort. No file was written.\n")
        row_count = len(records)
    elif args.matched_offers or args.frozen_forecasts:
        try:
            if args.matched_offers:
                matched, _ = read_capture(args.matched_offers)
                targets = matched["records"]
            else:
                targets = []
                for path in args.frozen_forecasts:
                    frozen, _ = read_capture(path)
                    if frozen.get("kind") not in MODELS:
                        raise ValueError("Expected a frozen prospective SimLab forecast file.")
                    targets.extend({"kind": "offer", "espn_game_id": row["game_id"],
                                    "game_start": row["game_start"]} for row in frozen["records"])
            records, row_count = capture_cohort_finals(targets)
        except (ValueError, OSError, KeyError, TypeError, AttributeError) as exc:
            parser.exit(1, f"Could not capture cohort finals: {exc}\n")
    else:
        with SessionLocal() as session:
            rows = session.execute(
                offer_query(datetime.now(UTC), offer_ids=args.offer_id, limit=args.limit, diverse=args.diverse)
            ).mappings().all()
            captured_at = datetime.now(UTC)
            records = [record for row in rows if (record := freeze_offer(row, captured_at)) is not None]
            attach_pregame_opponents(session, records, captured_at)
            if args.pregame and not records:
                diagnostic = summarize_recent_offers(session, captured_at, args.limit)
                parser.exit(1, f"No eligible evidence was captured. No file was written.\n{diagnostic}\n")
        row_count = len(rows)
    if not records:
        parser.exit(1, "No eligible evidence was captured. No file was written.\n")
    with args.output.open("x", encoding="utf-8") as output:
        json.dump({"schema_version": 1, "research_only": True, "records": records}, output, indent=2)
        output.write("\n")
    print(f"Captured {len(records)} records; excluded {row_count - len(records)}.")


def capture_finals(end_date: date, days: int, *, event_id: str | None = None) -> tuple[list[dict], int]:
    records = []
    row_count = 0
    for offset in reversed(range(days)):
        rows = fetch_final_stats(
            "NBA", end_date - timedelta(days=offset), record_diagnostics=False, only_event_id=event_id,
        )
        captured_at = datetime.now(UTC)
        minutes = {}
        for row in rows:
            value = row.get("actual")
            if (row.get("stat") == "Minutes" and row.get("status") == "played" and row.get("source") == "espn"
                    and type(value) in (int, float) and 0 < value <= 70):
                key = (row.get("provider_event_id"), row.get("provider_player_id"), row.get("game_time"))
                minutes.setdefault(key, set()).add(value)
        for row in rows:
            record = freeze_espn_final(row, captured_at)
            if record is None:
                continue
            key = (row.get("provider_event_id"), row.get("provider_player_id"), row.get("game_time"))
            values = minutes.get(key, set())
            if len(values) == 1:
                record["minutes"] = next(iter(values))
                attach_box_score_usage(record, row.get("team_offensive_opportunity"))
            records.append(record)
        row_count += len(rows)
    return records, row_count


def capture_cohort_finals(offers: list[dict]) -> tuple[list[dict], int]:
    eastern = ZoneInfo("America/New_York")
    now = datetime.now(UTC)
    events: set[tuple[date, str]] = set()
    for offer in offers:
        start = parsed_utc(offer.get("game_start"))
        event = str(offer.get("espn_game_id") or "")
        if offer.get("kind") != "offer" or not start or not event.isascii() or not event.isdecimal():
            raise ValueError("Expected matched offers with ESPN event IDs and game start times.")
        if start <= now:
            events.add((start.astimezone(eastern).date(), event))
    if len(events) > 30:
        raise ValueError("Capture at most 30 started events per cohort.")
    records = []
    row_count = 0
    for day, event in sorted(events):
        event_records, total = capture_finals(day, 1, event_id=event)
        records.extend(event_records)
        row_count += total
    return records, row_count


if __name__ == "__main__":
    main()
