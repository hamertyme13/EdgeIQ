"""Read frozen research batches and ESPN box scores only. Never update the ledger."""

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from datetime import UTC, date, datetime
from pathlib import Path

import requests

from analytics.simlab_prop_calibration import FROZEN_CUTOFF, _summary, _time
from scripts.freeze_simlab_segments import EASTERN, GOBLIN_OFFSET, OFFSETS
from utils.entity_normalization import canonical_matchup_key, canonical_team_key, same_person

ALIASES = {"NOP": "NO", "GSW": "GS"}
FIRST_HASH = "cd9d392e7cb5a8beb0ec0011e442c4aa90e7e44f0d5f66cfaca3d09195cfb300"


def frozen_rows(directory, *, goblin=False):
    seen = set()
    pattern = "simlab-goblin-*.json" if goblin else "simlab-segments-*.json"
    for path in sorted(directory.glob(pattern)):
        raw = path.read_bytes()
        digest = FIRST_HASH if path.name == "simlab-segments-2026-12-28.json" else path.with_suffix(".sha256").read_text().strip()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError(f"Checksum mismatch: {path}")
        batch = json.loads(raw)
        if not batch["research_only"] or _time(batch["cutoff"]) != FROZEN_CUTOFF:
            raise ValueError("Unexpected research batch")
        for row in batch["records"]:
            if goblin and (row["sport"], row["platform"], row["line_offer_type"]) != ("NBA", "PrizePicks", "goblin"):
                raise ValueError("Unexpected Goblin forecast")
            expected = GOBLIN_OFFSET if goblin else OFFSETS[row["sport"], row["stat"]]
            if (row["offset"] != expected
                    or not FROZEN_CUTOFF <= _time(row["predicted_at"]) <= _time(batch["frozen_at"]) < _time(row["start"])
                    or not all(0 < row[k] < 1 for k in ("baseline", "challenger"))):
                raise ValueError(f"Invalid frozen forecast: {path}")
            if row["market_key"] not in seen:
                seen.add(row["market_key"])
                yield {**row, "source": batch.get("source", "saved entry")}


def outcome(row, summary):
    header = summary.get("header", {})
    competitions = header.get("competitions", [])
    if len(competitions) != 1:
        return "missing competition"
    game = competitions[0]
    status = game.get("status", {}).get("type", {})
    if not status.get("completed") or status.get("name") != "STATUS_FINAL":
        return "not final"
    teams = [c["team"]["abbreviation"] for c in game["competitors"]]
    if (str(header.get("id")) != row["espn_event_id"] or _time(game["date"]) != _time(row["start"])
            or canonical_matchup_key("@".join(teams), ALIASES) != canonical_matchup_key(row["game"], ALIASES)):
        return "game mismatch"
    values = []
    for group in summary.get("boxscore", {}).get("players", []):
        if canonical_team_key(group["team"]["abbreviation"], ALIASES) != canonical_team_key(row["team"], ALIASES):
            continue
        for section in group.get("statistics", []):
            if row["sport"] == "NFL" and section.get("name", "").lower() != row["stat"].split()[0].lower():
                continue
            for athlete in section.get("athletes", []):
                if athlete.get("didNotPlay") or not same_person(athlete["athlete"]["displayName"], row["player"]):
                    continue
                labels = section.get("labels") or section.get("names") or []
                stats = dict(zip(labels, athlete.get("stats", []), strict=False))
                keys = {
                    "Points": ("PTS",), "Rebounds": ("REB",), "Assists": ("AST",),
                    "Points + Rebounds": ("PTS", "REB"), "Points + Assists": ("PTS", "AST"),
                    "Rebounds + Assists": ("REB", "AST"), "Points + Rebounds + Assists": ("PTS", "REB", "AST"),
                }.get(row["stat"]) if row["sport"] == "NBA" else ("YDS",)
                if not keys:
                    return "unsupported stat"
                if not all(str(stats.get(k, "")).lstrip("-").isdigit() for k in keys):
                    continue
                if row["sport"] == "NBA" and stats.get("MIN") in (None, "", "0", "0:00", "DNP"):
                    continue
                values.append(sum(int(stats[k]) for k in keys))
    if len(values) != 1:
        return "missing or ambiguous player/stat"
    if values[0] == row["line"]:
        return "push"
    return int((values[0] > row["line"]) == (row["direction"] == "Over"))


def score(rows, fetch):
    events, pairs, excluded = {}, defaultdict(list), Counter()
    players, games = defaultdict(set), defaultdict(set)
    for row in rows:
        if _time(row["start"]) > datetime.now(UTC):
            excluded["pregame"] += 1
            continue
        event = row["sport"], row["espn_event_id"]
        if event not in events:
            try:
                events[event] = fetch(*event)
            except (requests.RequestException, ValueError):
                events[event] = None
        result = outcome(row, events[event]) if events[event] else "ESPN unavailable"
        if isinstance(result, str):
            excluded[result] += 1
            continue
        for version in (row["model_version"], "all"):
            for stat in (row["stat"], "all stats"):
                key = f'{row.get("source", "saved entry")} | {row["sport"]} | {stat} | {version}'
                pairs[key].append((row["baseline"], row["challenger"], result))
                if row.get("player_id"):
                    players[key].add(row["player_id"])
                games[key].add(row["espn_event_id"])
    return {"excluded": dict(excluded), "results": {
        key: {**_summary(v), "games": len(games[key]), "players": len(players[key]) or None}
        for key, v in pairs.items()
    }}


def fetch(sport, event):
    path = "basketball/nba" if sport == "NBA" else "football/nfl"
    response = requests.get(f"https://site.api.espn.com/apis/site/v2/sports/{path}/summary",
                            params={"event": event}, timeout=10)
    response.raise_for_status()
    return response.json()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("--day", type=date.fromisoformat)
    parser.add_argument("--nba-goblin", action="store_true")
    args = parser.parse_args()
    rows = [r for r in frozen_rows(args.directory, goblin=args.nba_goblin)
            if not args.day or _time(r["start"]).astimezone(EASTERN).date() == args.day]
    print(json.dumps({"forecasts": len(rows), **score(rows, fetch)}, indent=2))


if __name__ == "__main__":
    main()
