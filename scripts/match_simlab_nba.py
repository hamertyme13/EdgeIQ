"""Match a frozen NBA offer batch to explicit ESPN identity evidence."""

import argparse
import json
from collections import Counter
from pathlib import Path
from zoneinfo import ZoneInfo

from analytics.simlab_nba_capture import resolve_espn_identity
from data.providers.espn import fetch_game_times
from services.offer_snapshot import parsed_utc


def fetch_batch_schedule(records: list[dict]) -> list[dict]:
    eastern = ZoneInfo("America/New_York")
    dates = set()
    for record in records:
        start = parsed_utc(record.get("game_start"))
        if record.get("kind") != "offer" or not start:
            raise ValueError("Expected pregame offers with valid start times.")
        dates.add(start.astimezone(eastern).date())
    if len(dates) > 7:
        raise ValueError("Live schedule lookup supports at most seven slate dates; supply a schedule file instead.")
    return [game for day in sorted(dates) for game in fetch_game_times("NBA", day)]


def match_batch(records: list[dict], links: list[dict], games: list[dict]) -> dict:
    matched, unmatched = [], []
    player_review: dict[tuple[str, str], dict] = {}
    for record in records:
        if record.get("kind") != "offer":
            raise ValueError("The capture must contain only pregame offers.")
        identity, reason = resolve_espn_identity(record, links, games)
        if identity is None:
            unmatched.append({"snapshot_id": record["snapshot_id"], "reason": reason})
            if reason in {"missing_player_link", "ambiguous_player_link"}:
                provider = str(record.get("source") or "").strip().casefold()
                player_id = str(record.get("player_id") or "").strip()
                if provider and player_id:
                    item = player_review.setdefault(
                        (provider, player_id),
                        {"provider": provider, "provider_player_id": player_id,
                         "reason": reason, "snapshot_ids": set(), "games": set(), "player_keys": set()},
                    )
                    item["snapshot_ids"].add(record["snapshot_id"])
                    if record.get("game"):
                        item["games"].add(record["game"])
                    if record.get("player_key"):
                        item["player_keys"].add(record["player_key"])
        else:
            matched.append(record | identity)
    return {"schema_version": 1, "research_only": True, "records": matched,
            "unmatched_snapshot_ids": [row["snapshot_id"] for row in unmatched],
            "unmatched_offers": unmatched,
            "unmatched_reason_counts": dict(Counter(row["reason"] for row in unmatched)),
            "player_link_review": [
                item | {key: sorted(item[key]) for key in ("snapshot_ids", "games", "player_keys")}
                for _, item in sorted(player_review.items())
            ]}


def _read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("offers", "player-links", "output"):
        parser.add_argument(f"--{name}", type=Path, required=True)
    schedule = parser.add_mutually_exclusive_group(required=True)
    schedule.add_argument("--schedule", type=Path)
    schedule.add_argument("--fetch-schedule", action="store_true")
    args = parser.parse_args()
    try:
        if args.output.exists():
            raise FileExistsError("Choose a new output path. Existing captures are not overwritten.")
        capture = _read(args.offers)
        if capture.get("schema_version") != 1 or capture.get("research_only") is not True:
            raise ValueError("Expected a version 1 SimLab research capture.")
        links = _read(args.player_links)
        records = capture["records"]
        games = _read(args.schedule) if args.schedule else fetch_batch_schedule(records)
        result = match_batch(records, links, games)
        with args.output.open("x", encoding="utf-8") as output:
            json.dump(result, output, indent=2)
            output.write("\n")
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        parser.exit(1, f"Could not match offers: {exc}\n")
    print(f"Matched {len(result['records'])}; unresolved {len(result['unmatched_snapshot_ids'])}.")


if __name__ == "__main__":
    main()
