"""Read-only CBBD cross-check for men's college basketball box scores."""

import hashlib
import os
from collections import Counter, defaultdict
from datetime import datetime, time, timedelta
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from data.providers.cache import get_json
from utils.entity_normalization import canonical_person_key

_BASE = "https://api.collegebasketballdata.com"
_EASTERN = ZoneInfo("America/New_York")


def _fetch(path, params, key):
    url = f"{_BASE}/{path}?{urlencode(params)}"
    scope = hashlib.sha256(key.encode()).hexdigest()
    response = get_json(url, cache_key=f"cbbd:{scope}:{url}", headers={"Authorization": f"Bearer {key}"},
                        timeout=8, ttl_seconds=1800)
    if getattr(response, "stale", False) or not isinstance(response.data, list):
        raise RuntimeError("College Basketball Data did not return a fresh box-score response.")
    return response.data


def compare_box_scores(espn_rows, games, boxes):
    event_ids = defaultdict(set)
    for game in games:
        if game.get("status") == "final" and game.get("sourceId") and game.get("id"):
            event_ids[str(game["sourceId"])].add(game["id"])
    athletes = defaultdict(set)
    incomplete = defaultdict(set)
    for box in boxes:
        for athlete in box.get("players") or []:
            rebounds = athlete.get("rebounds") or {}
            values = (athlete.get("points"), rebounds.get("total"), athlete.get("assists"))
            if not athlete.get("athleteSourceId"):
                continue
            key = (box.get("gameId"), str(athlete["athleteSourceId"]))
            if type(athlete.get("minutes")) not in (int, float) or not 0 < athlete["minutes"] <= 100:
                incomplete[key].add("invalid_or_missing_minutes")
                continue
            if not all(type(value) is int and value >= 0 for value in values):
                incomplete[key].add("invalid_or_missing_core_stats")
                continue
            athletes[key].add(
                (canonical_person_key(athlete.get("name")), *values, athlete.get("name"))
            )
    counts = Counter()
    unmatched_details = []
    stat_indexes = {"Points": 1, "Rebounds": 2, "Assists": 3}
    for row in espn_rows:
        index = stat_indexes.get(row.get("stat"))
        if not index or row.get("status") != "played":
            continue
        game_ids = event_ids[str(row.get("provider_event_id") or "")]
        comparison = {}
        if len(game_ids) != 1:
            reason = "ambiguous_final_game" if game_ids else "final_game_id_not_found"
        else:
            key = (next(iter(game_ids)), str(row.get("provider_player_id") or ""))
            matches = athletes[key]
            if len(matches) > 1 or (matches and incomplete[key]):
                reason = "conflicting_player_rows"
            elif not matches:
                reason = ",".join(sorted(incomplete[key])) or "player_id_not_found"
            else:
                match = next(iter(matches))
                player = canonical_person_key(row.get("player"))
                if player and match[0] == player:
                    counts["agreed" if match[index] == row["actual"] else "disagreed"] += 1
                    continue
                reason = "player_name_differs_for_same_id"
                comparison = {"cbbd_player": match[4], "cbbd_actual": match[index]}
        counts["unmatched"] += 1
        if len(unmatched_details) < 30:
            unmatched_details.append({
                "game": row.get("game"), "player": row.get("player"), "stat": row["stat"],
                "espn_actual": row.get("actual"), "reason": reason,
                "espn_event_id": row.get("provider_event_id"), "espn_player_id": row.get("provider_player_id"),
                **comparison,
            })
    return dict.fromkeys(("agreed", "disagreed", "unmatched"), 0) | dict(counts) | {
        "unmatched_details": unmatched_details,
    }


def crosscheck_day(day, espn_rows):
    key = os.getenv("CBBD_API_KEY", "").strip()
    if not key:
        return {"status": "setup_required"}
    begin = datetime.combine(day, time.min, _EASTERN)
    end = datetime.combine(day + timedelta(days=1), time.min, _EASTERN) - timedelta(milliseconds=1)
    params = {"startDateRange": begin.isoformat(), "endDateRange": end.isoformat()}
    games = _fetch("games", params, key)
    boxes = _fetch("games/players", params, key)
    return {"status": "checked", "date": day.isoformat(), **compare_box_scores(espn_rows, games, boxes)}
