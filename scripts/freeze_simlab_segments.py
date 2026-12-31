"""Freeze pregame standard-line forecasts for a read-only, paired research comparison."""

import argparse
import hashlib
import json
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests

from analytics.simlab_prop_calibration import FROZEN_CUTOFF, _probability, _time
from scripts.score_simlab_prop_calibration import read_forecasts
from utils.entity_normalization import canonical_matchup_key

OFFSETS = {
    ("NFL", "Passing Yards"): -0.5464210091723487,
    ("NFL", "Receiving Yards"): -0.24741248643593394,
    ("NBA", "Points + Rebounds + Assists"): -0.3128529286148307,
}
EASTERN = ZoneInfo("America/New_York")
GOBLIN_OFFSET = 0.5000413082082389


def freeze(rows, games, now, *, goblin=False):
    records = {}
    for row in sorted(rows, key=lambda r: (_time(r["predicted_at"]) or now, r["id"])):
        segment = row["sport"], row["stat"]
        key = row["independent_market_key"]
        if goblin:
            if row["sport"] != "NBA" or row["platform"] != "PrizePicks" or row["line_offer_type"] != "goblin":
                continue
            offset = GOBLIN_OFFSET
        else:
            if segment not in OFFSETS or row["line_offer_type"] != "standard":
                continue
            offset = OFFSETS[segment]
        if (not key or row["status"] != "Pending"
                or row["legacy_quarantined"]
                or not row["model_version"] or row["direction"] not in ("Over", "Under")
                or not 0 < (row["probability"] or 0) < 100):
            continue
        start = _time(row["game_time"])
        match = canonical_matchup_key(row["game"], {"NOP": "NO", "GSW": "GS"})
        event = games.get((row["sport"], match, start))
        if not event or start <= now or not all(
            (t := _time(row[field])) and FROZEN_CUTOFF <= t <= now
            for field in ("predicted_at", "feature_as_of", "placed_at")
        ):
            continue
        record = {k: row[k] for k in ("id", "player", "team", "sport", "stat", "direction",
                                     "line", "game", "model_version", "platform", "line_offer_type")}
        records.setdefault(key, dict(record, market_key=key, espn_event_id=event,
            start=start.isoformat(), predicted_at=_time(row["predicted_at"]).isoformat(),
            offset=offset, baseline=_probability(row), challenger=_probability(row, offset)))
    return list(records.values())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("day", type=date.fromisoformat)
    parser.add_argument("output", type=Path)
    parser.add_argument("--incremental", action="store_true")
    parser.add_argument("--nba-goblin", action="store_true")
    args = parser.parse_args()
    rows = read_forecasts()
    games = {}
    for sport, path in (("NBA", "basketball/nba"), ("NFL", "football/nfl")):
        if args.nba_goblin and sport != "NBA":
            continue
        response = requests.get(f"https://site.api.espn.com/apis/site/v2/sports/{path}/scoreboard",
                                params={"dates": args.day.strftime("%Y%m%d")}, timeout=10)
        response.raise_for_status()
        for event in response.json()["events"]:
            start = _time(event["date"])
            if event["status"]["type"]["state"] == "pre" and start.astimezone(EASTERN).date() == args.day:
                games[sport, canonical_matchup_key(event["shortName"]), start] = event["id"]
    now = datetime.now(UTC)
    records = freeze(rows, games, now, goblin=args.nba_goblin)
    prefix = "simlab-goblin" if args.nba_goblin else "simlab-segments"
    if args.incremental:
        seen = set()
        for path in args.output.parent.glob(f"{prefix}-*.json"):
            batch = json.loads(path.read_text())
            seen.update(r["market_key"] for r in batch["records"])
        records = [r for r in records if r["market_key"] not in seen]
        if not records:
            print("No new eligible pregame forecasts.")
            return
        args.output = args.output.with_name(f"{prefix}-{args.day}-{now:%H%M%S%f}.json")
    if not records or any(_time(r["start"]) <= datetime.now(UTC) for r in records):
        raise SystemExit("No safe pregame batch to freeze.")
    payload = dict(research_only=True, cutoff=FROZEN_CUTOFF.isoformat(), frozen_at=now.isoformat(),
                   records=records)
    raw = json.dumps(payload, indent=2, sort_keys=True, allow_nan=False).encode()
    with args.output.open("xb") as handle:
        handle.write(raw)
    args.output.with_suffix(".sha256").write_text(hashlib.sha256(raw).hexdigest())
    print(now, len(records), hashlib.sha256(raw).hexdigest())
    for row in records:
        print(row["player"], row["stat"], row["model_version"], row["espn_event_id"])


if __name__ == "__main__":
    main()
