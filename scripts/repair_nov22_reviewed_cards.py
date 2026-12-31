"""Replay the exact-offer repair for desktop entries 3001, 3128 and 3129."""

import argparse
import json
import os
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import inspect

from repository.database import SessionLocal
from repository.models.entry_model import EntryModel
from repository.models.entry_prop_model import EntryPropModel
from repository.models.prediction_record_model import PredictionRecordModel
from repository.repositories.entry_repository import EntryRepository
from repository.repositories.final_stats_repository import FinalStatsRepository
from web.app import _check_entry_result, _confirmed_final_stat_for_entry, named_operation_lock

REPAIRS = {
    3001: ("real", "Ivica Zubac", "Rebounds", 10.5, "300002", "PHX", "", "", "16997848",
           "IND", "IND @ PHI", "2026-11-15T18:00:00Z", 5, "https://www.nba.com/game/0022600236/box-score"),
    **{i: ("paper", "Dustin Wolf", "Saves", 20.5, "218336", "CGY", "CHI @ CGY", "2026-11-24T00:30Z",
           "17277778", "CGY", "CHI @ CGY", "2026-11-21T20:30:00Z", 29,
           "https://www.nhl.com/news/chicago-blackhawks-calgary-flames-game-recap-november-21-2026") for i in (3128, 3129)},
}


def snapshot(row):
    return {column.key: getattr(row, column.key) for column in inspect(row).mapper.column_attrs}


def run(apply):
    with named_operation_lock("settlement-refresh") as acquired, SessionLocal() as session:
        if not acquired:
            raise RuntimeError("Settlement is already running.")
        changes, finals, cards = {}, {}, {}
        for entry_id, spec in REPAIRS.items():
            mode, player, stat, line, player_id, old_team, old_game, old_start, offer, team, game, start, actual, url = spec
            entry = session.get(EntryModel, entry_id, with_for_update=apply)
            eligible = entry and (entry.status == "Pending" or
                                  (entry_id == 3001 and entry.status == "Settled" and entry.result == "Loss"))
            if not eligible or (entry.entry_mode, entry.platform) != (mode, "PrizePicks"):
                raise RuntimeError(f"Entry {entry_id} no longer matches the reviewed pending card.")
            props = session.query(EntryPropModel).filter_by(entry_id=entry_id).all()
            matches = [p for p in props if (p.player_name, p.stat, p.line, p.direction, p.provider_player_id)
                       == (player, stat, line, "Over", player_id)]
            if len(matches) != 1:
                raise RuntimeError(f"No unique reviewed leg for {entry_id}.")
            prop = matches[0]
            if (prop.team, prop.game or "", prop.game_time or "") != (old_team, old_game, old_start):
                raise RuntimeError(f"Stored matchup changed for {entry_id}.")
            if prop.provider_offer_id not in ("", None, offer):
                raise RuntimeError(f"Saved offer changed for {entry_id}.")
            fix = dict(team=team, game=game, game_time=start, provider_offer_id=offer)
            changes[entry_id] = (prop, fix)
            cards[entry_id] = EntryRepository.get_by_id(entry_id)
            repaired = {**next(p for p in cards[entry_id]["props"] if p["entry_prop_id"] == prop.id), **fix}
            found = _confirmed_final_stat_for_entry(repaired, cards[entry_id])
            if found and (found.get("actual"), found.get("status")) != (actual, "played"):
                raise RuntimeError(f"Local final conflicts with the official box score for {entry_id}.")
            if not found:
                finals[offer] = {**fix, "player": player, "sport": prop.sport, "stat": stat,
                                 "game_date": start[:10], "actual": actual, "status": "played",
                                 "source": "official_league_box_score"}
            if any(not _confirmed_final_stat_for_entry(leg, cards[entry_id])
                   for leg in cards[entry_id]["props"] if leg["entry_prop_id"] != prop.id):
                raise RuntimeError(f"Another leg is unresolved for {entry_id}.")
        report = {"repairs": {key: fix for key, (_, fix) in changes.items()}, "missing_finals": list(finals.values())}
        if not apply:
            return report
        backup = Path(".edgeiq_backups") / f"nov22-reviewed-cards-{datetime.now(UTC):%Y%m%dT%H%M%S%f}.json"
        backup.parent.mkdir(exist_ok=True)
        fd = os.open(backup, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as stream:
            json.dump({
                "cards": cards, "reviewed_sources": REPAIRS,
                "predictions": [snapshot(row) for row in session.query(PredictionRecordModel)
                                .filter(PredictionRecordModel.entry_id.in_(REPAIRS)).all()],
            }, stream, default=str)
        if finals:
            FinalStatsRepository.upsert_many(list(finals.values()))
        for prop, fix in changes.values():
            for field, value in fix.items():
                setattr(prop, field, value)
        session.commit()
        report["backup"] = str(backup)
        report["settled"] = {}
        for entry_id in changes:
            current = EntryRepository.get_by_id(entry_id)
            if current and all(_confirmed_final_stat_for_entry(leg, current) for leg in current["props"]):
                result = _check_entry_result(current, allow_estimates=False)
                report["settled"][entry_id] = result["result"] if result["settled"] else "Pending"
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true")
    print(json.dumps(run(parser.parse_args().apply), indent=2))
