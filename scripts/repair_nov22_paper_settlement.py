"""One-time repair for the twelve paper cards reviewed on November 22, 2026."""

import argparse
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from repository.repositories.entry_repository import EntryRepository
from repository.repositories.final_stats_repository import FinalStatsRepository
from web.app import (
    _check_entry_result,
    _confirmed_final_stat_for_entry,
    _parse_game_time,
    named_operation_lock,
)

IDS = set(range(3112, 3124))
EASTERN = ZoneInfo("America/New_York")
FINALS = {
    ("Dwight Phillips Jr.", "Rushing Yards"): ("UGA", "UGA @ SCAR", 32, "https://georgiadogs.com/sports/football/stats/2026/south-carolina/boxscore/26397"),
    ("LaNorris Sellers", "Passing Yards"): ("SCAR", "UGA @ SCAR", 87, "https://georgiadogs.com/sports/football/stats/2026/south-carolina/boxscore/26397"),
    ("Nico Radicic", "Kicking Points"): ("IND", "IND @ WASH", 2, "https://iuhoosiers.com/sports/football/stats/2026/washington/boxscore/28513"),
}


def run(apply: bool) -> dict:
    with named_operation_lock("settlement-refresh") as acquired:
        if not acquired:
            raise RuntimeError("The settlement worker is already running.")
        entries = [entry for entry in EntryRepository.pending() if entry["id"] in IDS]
        rows = {}
        preview = []
        for entry in entries:
            if entry["entry_mode"] != "paper" or entry["platform"] != "PrizePicks":
                raise RuntimeError(f"Unexpected card identity: #{entry['id']}")
            missing = []
            for prop in entry["props"]:
                key = (prop["player"], prop["stat"])
                if _confirmed_final_stat_for_entry(prop, entry):
                    continue
                team, game, actual, url = FINALS.get(key, ("", "", None, ""))
                start = _parse_game_time(prop.get("game_time"))
                if (actual is None or prop["sport"] != "NCAAF" or prop["team"] != team
                        or prop["game"] != game or not start
                        or start.astimezone(EASTERN).date().isoformat() != "2026-11-21"):
                    missing.append({"player": key[0], "stat": key[1], "team": prop.get("team"), "game": prop.get("game")})
                    continue
                rows[key] = {
                    "player": key[0], "stat": key[1], "team": team, "game": game,
                    "game_date": "2026-11-21", "sport": "NCAAF", "actual": actual,
                    "status": "played", "source": "official_college_box_score", "source_url": url,
                }
            preview.append({"id": entry["id"], "unmatched": missing})
        result = {"entries": preview, "verified_finals": list(rows.values()), "settled": [], "backup": None}
        if not apply or not entries:
            return result
        path = Path(".edgeiq_backups") / f"nov22-paper-repair-{datetime.now(UTC):%Y%m%dT%H%M%S%f}.json"
        path.parent.mkdir(exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump({"entries": entries, "verified_finals": result["verified_finals"]}, stream, default=str)
        result["backup"] = str(path)
        if rows:
            result["imported"] = FinalStatsRepository.upsert_many(list(rows.values()))
        for entry in entries:
            if not all(_confirmed_final_stat_for_entry(prop, entry) for prop in entry["props"]):
                continue
            check = _check_entry_result(entry, allow_estimates=False)
            if check["settled"]:
                result["settled"].append({"id": entry["id"], "result": check["result"]})
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    print(json.dumps(run(parser.parse_args().apply), indent=2))
