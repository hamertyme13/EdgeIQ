"""Audit ESPN NHL shot totals against completed box scores. Dry run by default."""
import argparse
import json
import os
from collections import Counter
from datetime import UTC, date, datetime, timezone
from pathlib import Path

from sqlalchemy import text

from data.providers import espn
from data.providers.cache import read_cached_json
from repository.database import engine
from utils.entity_normalization import canonical_matchup_key, canonical_person_key


def key(day, game, team, player_id, name):
    person = canonical_person_key(name)
    aliases = {("4565275", "nicholasrobertson"): "nickrobertson",
               ("5104716", "maxwellcrozier"): "maxcrozier"}
    matchup = canonical_matchup_key(game, sport="NHL")
    return (day, tuple(sorted(matchup.split("@"))), team.upper(),
            str(player_id), aliases.get((str(player_id), person), person))


def finals(days):
    base = espn._BASE + "/" + espn._SPORT_PATHS["NHL"]
    totals = {}
    games = set()
    for day in sorted(days):
        board = read_cached_json(base + "/scoreboard?dates=" + day.replace("-", ""))
        if not board:
            continue
        for event in board.data.get("events", []):
            if not event["competitions"][0]["status"]["type"].get("completed"):
                continue
            event_id = str(event["id"])
            box = read_cached_json(base + "/summary?event=" + event_id + "#final")
            if not box:
                continue
            summary = box.data
            game = espn._matchup(summary)
            if canonical_matchup_key(game, sport="NHL") != canonical_matchup_key(event["shortName"], sport="NHL"):
                continue
            games.add(event_id)
            for team in summary["boxscore"]["players"]:
                for group in team["statistics"]:
                    keys = group.get("keys") or []
                    if "shotsTotal" not in keys:
                        continue
                    pos = keys.index("shotsTotal")
                    for athlete in group["athletes"]:
                        values = athlete.get("stats") or []
                        if athlete.get("didNotPlay") or len(values) <= pos or not str(values[pos]).isdigit():
                            continue
                        player = athlete["athlete"]
                        identity = key(day, game, team["team"]["abbreviation"], player["id"], player["displayName"])
                        value = (int(values[pos]), event_id)
                        if identity in totals and totals[identity] != value:
                            totals[identity] = None
                        else:
                            totals[identity] = value
    return totals, games


def audit(apply=False):
    with engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT id, game_date, game, team, provider_player_id, player, actual, imported_at
            FROM final_player_stats WHERE sport='NHL' AND stat='Shots on Goal'
              AND source='espn' AND status='played' AND game_date < :today
        """), {"today": date.today().isoformat()}).mappings().all()
        totals, games = finals({row["game_date"] for row in rows})
        changes, unmatched = [], []
        for row in rows:
            fact = totals.get(key(row["game_date"], row["game"], row["team"],
                                  row["provider_player_id"], row["player"]))
            if not fact:
                unmatched.append(row)
            elif row["actual"] != fact[0]:
                changes.append({**row, "new": fact[0], "espn_event": fact[1]})
        print("games", len(games), "rows", len(rows), "unmatched", len(unmatched),
              "changes", len(changes), "unchanged", len(rows)-len(changes)-len(unmatched))
        print("unmatched by game", Counter(r["game"] for r in unmatched).most_common(5))
        if not apply or not changes:
            return
        if unmatched:
            raise RuntimeError("Resolve unmatched rows before applying.")
        if engine.dialect.name != "postgresql" or engine.url.host not in {"localhost", "127.0.0.1"}:
            raise RuntimeError("Only the local desktop database is supported.")
        for table in ("entry_props", "prediction_records", "shadow_predictions", "board_offer_observations"):
            condition = {"shadow_predictions": "AND actual IS NOT NULL",
                         "board_offer_observations": "AND actual IS NOT NULL"}.get(table, "")
            count = conn.scalar(text(f"""SELECT count(*) FROM {table} WHERE sport='NHL'
                AND lower(stat) IN ('sog','shots on goal') {condition}"""))
            if count:
                raise RuntimeError(f"Linked {table} require separate regrading: {count}")
        stamp = datetime.now(UTC)
        backup = Path(".edgeiq_cache") / "repairs" / f"nhl-sog-{stamp:%Y%m%dT%H%M%S%f}.json"
        backup.parent.mkdir(parents=True, exist_ok=True)
        features = conn.execute(text("""SELECT * FROM player_features WHERE sport='NHL'
            AND stat='Shots on Goal' AND player=ANY(:players)"""),
            {"players": sorted({row["player"] for row in changes})}).mappings().all()
        with os.fdopen(os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as handle:
            json.dump({"changes": changes, "features": [dict(r) for r in features]}, handle, default=str)
            handle.flush()
            os.fsync(handle.fileno())
        print("backup", backup)
        updated = conn.execute(text("""UPDATE final_player_stats SET actual=:new, imported_at=:stamp
            WHERE id=:id AND actual=:actual AND imported_at=:imported_at AND sport='NHL'
            AND stat='Shots on Goal' AND source='espn' AND status='played'"""),
            [{**row, "stamp": stamp} for row in changes])
        if updated.rowcount != len(changes):
            raise RuntimeError("Concurrent change detected; rolling back.")
        if features:
            conn.execute(text("""UPDATE player_features SET materialized_at=:expired
                WHERE id=ANY(:ids) AND sport='NHL' AND stat='Shots on Goal'"""),
                {"ids": [row["id"] for row in features], "expired": datetime(1970, 1, 1, tzinfo=UTC)})
        conn.commit()
        print("corrected", updated.rowcount, "expired features", len(features))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    audit(parser.parse_args().apply)
