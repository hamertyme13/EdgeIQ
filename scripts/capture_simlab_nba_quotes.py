"""Capture live paired NBA quote evidence without changing the ledger."""

import argparse
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv

from analytics.simlab_nba_market import match_scheduled_odds_event
from analytics.simlab_sharp_quotes import SHARP_SOURCE
from data.providers.espn import _SPORT_PATHS, _scoreboard, fetch_game_times
from data.providers.sharpapi import _BASE as SHARP_ODDS_URL
from scripts.score_simlab_nba import read_capture
from services.odds import BASE_URL, DEFAULT_PROP_BOOKMAKERS, DFS_BOOKS
from services.offer_snapshot import parsed_utc


def capture(offers: list[dict], api_key: str, *, feed: str = "odds-api") -> list[dict]:
    now = datetime.now(UTC)
    eastern = ZoneInfo("America/New_York")
    targets = {(offer.get("espn_game_id"), start) for offer in offers if offer.get("kind") == "offer"
               and offer.get("espn_game_id") and (start := parsed_utc(offer.get("game_start"))) and now < start}
    if not targets:
        return []
    days = {start.astimezone(eastern).date() for _, start in targets}
    if len(days) != 1 or len(targets) > 15:
        raise ValueError("Capture one NBA slate of at most 15 games.")
    day = days.pop()
    scoreboard = _scoreboard(_SPORT_PATHS["NBA"], day, ttl_seconds=0)
    observed = datetime.now(UTC).isoformat()
    states = {str(row["id"]): (row.get("status") or {}).get("type", {}).get("state")
              for row in scoreboard.get("events", [])}
    schedules = [row | {"observed_at": observed, "state": states.get(row["provider_event_id"])}
                 for row in fetch_game_times("NBA", day)
                 if (row["provider_event_id"], parsed_utc(row["game_time"])) in targets]
    if not any(row["state"] == "pre" for row in schedules):
        return []
    if feed == "sharpapi":
        return capture_sharp_quotes(schedules, api_key)

    def fetch(path: str, **params):
        try:
            response = requests.get(f"{BASE_URL}/basketball_nba/{path}",
                                    params={"apiKey": api_key, **params}, timeout=8)
            return response.json() if response.ok else None
        except (requests.RequestException, ValueError):
            return None

    events = fetch("events", dateFormat="iso")
    if not isinstance(events, list):
        raise RuntimeError("The Odds API event index was unavailable.")

    def quote(schedule):
        event = match_scheduled_odds_event(schedule, events, datetime.now(UTC))
        if not event:
            return None
        payload = fetch(f"events/{event['id']}/odds", markets="player_points,player_rebounds,player_assists",
                        bookmakers=",".join(book for book in DEFAULT_PROP_BOOKMAKERS if book not in DFS_BOOKS),
                        oddsFormat="american", dateFormat="iso")
        captured = datetime.now(UTC)
        if not isinstance(payload, dict) or captured >= parsed_utc(schedule["game_time"]):
            return None
        return {"kind": "sportsbook_event", "source": "The Odds API", "event": payload,
                "captured_at": captured.isoformat(), "espn_game_id": schedule["provider_event_id"],
                "espn_schedule": schedule, "odds_events": events}

    with ThreadPoolExecutor(max_workers=4) as pool:
        return [row for row in pool.map(quote, schedules) if row is not None]


def capture_sharp_quotes(schedules: list[dict], api_key: str) -> list[dict]:
    captures = {}
    for row in schedules:
        if row["state"] != "pre":
            continue
        key = (parsed_utc(row["game_time"]), row["away_team"], row["home_team"])
        if key in captures:
            raise ValueError("The ESPN schedule contains a duplicate matchup.")
        captures[key] = {"kind": "sportsbook_event", "source": SHARP_SOURCE,
                         "espn_game_id": row["provider_event_id"], "espn_schedule": row, "rows": []}
    params = {"sportsbook": "draftkings", "league": "nba", "market": "props",
              "is_live": "false", "is_main_line": "true", "limit": 200}
    seen_cursors = set()
    for _ in range(4):
        try:
            response = requests.get(SHARP_ODDS_URL, params=params, headers={"X-API-Key": api_key}, timeout=6)
            if not response.ok:
                raise RuntimeError(f"SharpAPI market request returned HTTP {response.status_code}.")
            payload = response.json()
        except (requests.RequestException, ValueError):
            raise RuntimeError("SharpAPI market request did not return readable data.") from None
        observed = datetime.now(UTC)
        for row in payload.get("data") or []:
            start = parsed_utc(row.get("event_start_time"))
            match = captures.get((start, row.get("away_team"), row.get("home_team")))
            if match and observed < start:
                match["captured_at"] = observed.isoformat()
                match["rows"].append(row)
        page = payload.get("pagination") or {}
        cursor = page.get("next_cursor")
        if not page.get("has_more") or not cursor or cursor in seen_cursors:
            break
        seen_cursors.add(cursor)
        params["cursor"] = cursor
    return [capture for (start, _, _), capture in captures.items()
            if capture["rows"] and datetime.now(UTC) < start]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--matched-offers", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--feed", choices=("odds-api", "sharpapi"), default="odds-api")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a new output path; existing evidence is not overwritten.")
    load_dotenv()
    env_var = "SHARPAPI_API_KEY" if args.feed == "sharpapi" else "ODDS_API_KEY"
    key = os.getenv(env_var, "").strip()
    if not key:
        parser.error(f"{env_var} is not configured.")
    try:
        matched, _ = read_capture(args.matched_offers)
        records = capture(matched["records"], key, feed=args.feed)
        if not records:
            parser.exit(1, "No qualifying pregame odds events; no file was written.\n")
        with args.output.open("x", encoding="utf-8") as handle:
            json.dump({"schema_version": 1, "research_only": True, "records": records}, handle, indent=2)
    except (OSError, ValueError, TypeError, KeyError, RuntimeError) as exc:
        parser.exit(1, f"Market capture failed: {exc}\n")
    print(f"Saved quote evidence for {len(records)} games.")


if __name__ == "__main__":
    main()
