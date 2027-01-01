"""Corroborate missing ESPN appearances with the official pregame report."""
import logging
import re
from datetime import UTC, datetime, timedelta
from io import BytesIO
from zoneinfo import ZoneInfo

import requests
from pypdf import PdfReader

from data.providers import espn
from utils.entity_normalization import same_person

_ET = ZoneInfo("America/New_York")
_REPORT = "https://ak-static.cms.nba.com/referee/injury/Injury-Report_"


def _team(code):
    return {"NO": "NOP", "NY": "NYK", "GS": "GSW", "SA": "SAS", "UTAH": "UTA",
            "WSH": "WAS"}.get(code, code)


def _event_game(event):
    competitors = (event.get("competitions") or [{}])[0].get("competitors", [])
    sides = {c["homeAway"]: _team(c["team"]["abbreviation"]) for c in competitors}
    if len(competitors) != 2 or set(sides) != {"away", "home"}:
        return ""
    return f"{sides['away']}@{sides['home']}"


def _report(start, cache):
    for minutes in (15, 30, 45, 60):
        stamp = start - timedelta(minutes=minutes)
        url = _REPORT + stamp.strftime("%Y-%m-%d_%I_%M%p.pdf")
        if url not in cache:
            response = requests.get(url, timeout=6)
            cache[url] = ""
            if response.status_code == 200 and response.content.startswith(b"%PDF"):
                pages = PdfReader(BytesIO(response.content)).pages
                cache[url] = " ".join(" ".join(p.extract_text().split()) for p in pages)
        if cache[url]:
            return url, cache[url]
    return "", ""


def _listed_out(report, start, game, team_name, player, opponent):
    # Limit the match to this game's team block, never the opposing roster.
    date = start.strftime("%m/%d/%Y %I:%M (ET)")
    pattern = rf"{re.escape(date)}\s+{re.escape(game)}\s+"
    blocks = re.split(pattern, report)
    if len(blocks) != 2:
        return False
    block = re.split(r"\d{2}/\d{2}/\d{4} \d{2}:\d{2} \(ET\) [A-Z]+@", blocks[1])[0]
    if block.count(team_name) != 1 or block.count(opponent) > 1:
        return False
    roster = block.split(team_name, 1)[1].split(opponent, 1)[0]
    first, _, last = player.rpartition(" ")
    if not first:
        return False
    return bool(re.search(rf"(?<!\w){re.escape(last)},\s+{re.escape(first)}\s+Out\b", roster))


def confirmed_dnp(prop, cache):
    if prop.get("sport") != "NBA" or prop.get("actual") is not None:
        return None
    try:
        start = datetime.fromisoformat(prop["game_time"].replace("Z", "+00:00"))
        if not start.tzinfo or datetime.now(UTC) < start + timedelta(hours=2):
            return None
        start = start.astimezone(_ET)
        game = "@".join(map(_team, prop["game"].replace(" ", "").upper().split("@")))
        team = _team(prop["team"].upper())
        if team not in game.split("@"):
            return None
        path = espn._SPORT_PATHS["NBA"]
        key = start.date()
        if key not in cache:
            cache[key] = espn._scoreboard(path, key)
        matches = [event for event in cache[key]["events"]
                   if event["status"]["type"]["completed"]
                   and datetime.fromisoformat(event["date"].replace("Z", "+00:00")) == start
                   and _event_game(event) == game]
        if len(matches) != 1:
            return None
        for event in matches:
            event_id = str(event["id"])
            if event_id not in cache:
                cache[event_id] = espn._summary(path, event_id, cache_variant="final")
            summary = cache[event_id]
            if "@".join(map(_team, espn._matchup(summary).split("@"))) != game:
                continue
            groups = summary["boxscore"]["players"]
            if len(groups) != 2 or {_team(g["team"]["abbreviation"]) for g in groups} != set(game.split("@")):
                return None
            for group in groups:
                players = group["statistics"][0]["athletes"]
                if len(players) < 5 or any(same_person(p["athlete"]["displayName"], prop["player"])
                                           for p in players):
                    return None
                # A truncated roster can omit a player who actually appeared.
                stats = group["statistics"][0]
                minutes = (stats.get("labels") or []).index("MIN")
                total = 0
                for row in players:
                    if row.get("didNotPlay"):
                        continue
                    value = str(row["stats"][minutes])
                    whole, _, seconds = value.partition(":")
                    total += int(whole) * 60 + int(seconds or 0)
                period = event["status"]["period"]
                if period < 4 or abs(total - (240 + 25 * (period - 4)) * 60) > 600:
                    return None
            names = {_team(g["team"]["abbreviation"]): g["team"]["displayName"] for g in groups}
            opponent = next(value for code, value in names.items() if code != team)
            url, report = _report(start, cache)
            if _listed_out(report, start, game, names[team], prop["player"], opponent):
                return {"status": "dnp", "actual": None, "source": "nba_injury_report",
                        "game": game, "player": prop["player"], "source_url": url,
                        "espn_event_id": event_id}
    except Exception:
        logging.getLogger(__name__).warning("NBA DNP verification unavailable", exc_info=True)
    return None
