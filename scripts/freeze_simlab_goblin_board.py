"""Prospective PrizePicks board study. No entry creation, settlement or model updates."""

import argparse
import hashlib
import json
from collections import Counter, defaultdict
from datetime import UTC, date, datetime
from pathlib import Path

import requests
from sqlalchemy import text

from analytics.probabilistic_forecast import forecast_prop
from analytics.simlab_prop_calibration import FROZEN_CUTOFF, _probability, _time
from data.providers.prizepicks import fetch_projections
from scripts.freeze_simlab_segments import EASTERN, GOBLIN_OFFSET
from scripts.score_simlab_segments import ALIASES, frozen_rows
from utils.entity_normalization import canonical_matchup_key, canonical_team_key
from utils.stat_normalization import canonical_stat_label

COMPONENTS = {
    "Points": ("Points",), "Rebounds": ("Rebounds",), "Assists": ("Assists",),
    "Points + Rebounds": ("Points", "Rebounds"), "Points + Assists": ("Points", "Assists"),
    "Rebounds + Assists": ("Rebounds", "Assists"),
    "Points + Rebounds + Assists": ("Points", "Rebounds", "Assists"),
}


def histories(players, day, now):
    from repository.database import engine

    if engine.url.get_backend_name() != "postgresql" or engine.url.host not in {"localhost", "127.0.0.1", "::1", None}:
        raise RuntimeError("Local PostgreSQL required")
    values = defaultdict(lambda: defaultdict(set))
    with engine.connect() as connection:
        connection.exec_driver_sql("SET TRANSACTION READ ONLY")
        query = text("""
            SELECT player, team, game, game_date, stat, actual, imported_at FROM final_player_stats
            WHERE sport='NBA' AND player = ANY(:players) AND source='espn' AND status='played'
            AND season_type='regular' AND game_date >= :first AND game_date < :day
            AND stat IN ('Points','Rebounds','Assists','Minutes') AND actual IS NOT NULL
        """)
        for row in connection.execute(query, {"players": sorted(players), "first": "2026-10-01",
                                              "day": day.isoformat()}).mappings():
            imported = _time(row["imported_at"])
            if imported and imported <= now:
                key = row["player"], canonical_team_key(row["team"], ALIASES), row["game_date"], row["game"]
                values[key][row["stat"]].add(float(row["actual"]))
    result = defaultdict(list)
    for (player, team, game_date, game), stats in values.items():
        if not game or any(len(v) != 1 for v in stats.values()):
            continue
        stats = {k: next(iter(v)) for k, v in stats.items()}
        minutes = stats.get("Minutes", 0)
        if not 0 < minutes <= 65:
            continue
        for stat, keys in COMPONENTS.items():
            if all(k in stats and 0 <= stats[k] <= 100 for k in keys):
                result[player, team, stat].append(dict(game_date=game_date, game=game, team=team,
                    actual=sum(stats[k] for k in keys), verified_minutes=minutes, minutes=minutes,
                    source="espn", status="played", season_type="regular"))
    return result


def select_offers(board, games, now, rejected):
    options = defaultdict(list)
    for offer in board:
        if offer["league"] != "NBA" or offer["odds_type"] not in {"standard", "goblin"}:
            continue
        start = _time(offer["game_time"])
        game = canonical_matchup_key(offer["game"], ALIASES)
        if (game, start) not in games or start <= now:
            continue
        stat = canonical_stat_label(offer["stat"])
        if stat not in COMPONENTS:
            rejected["unsupported stat"] += 1
            continue
        observed = _time(offer["provider_offer_verified_at"])
        if (offer["status"] != "pre_game" or offer["stale"] or offer["is_promo"]
                or not observed or not 0 <= (now - observed).total_seconds() <= 300
                or not all(offer[k] for k in ("player_id", "projection_id", "provider_game_id", "player"))
                or canonical_team_key(offer["team"], ALIASES) not in game.split("@")
                or not 0 < (offer["line"] or 0) <= 100):
            rejected["unverified offer"] += 1
            continue
        key = (offer["player_id"], offer["player"], offer["team"], offer["provider_game_id"], game, start, stat)
        options[key].append(offer)
    for key, offers in options.items():
        standards = {o["line"] for o in offers if o["odds_type"] == "standard"}
        goblins = [o for o in offers if o["odds_type"] == "goblin"]
        if not goblins:
            continue
        if len(standards) != 1:
            rejected["missing or ambiguous standard"] += 1
            continue
        standard = standards.pop()
        eligible = [o for o in goblins if o["line"] < standard]
        if not eligible:
            rejected["not discounted"] += 1
            continue
        # One closest discount per player and stat, selected before seeing forecasts.
        yield key, max(eligible, key=lambda o: (o["line"], o["projection_id"])), standard


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("day", type=date.fromisoformat)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    response = requests.get("https://site.api.espn.com/apis/site/v2/sports/basketball/nba/scoreboard",
                            params={"dates": args.day.strftime("%Y%m%d")}, timeout=10)
    response.raise_for_status()
    games = {(canonical_matchup_key(e["shortName"], ALIASES), _time(e["date"])): e["id"]
             for e in response.json()["events"] if e["status"]["type"]["state"] == "pre"
             and _time(e["date"]).astimezone(EASTERN).date() == args.day}
    board = fetch_projections()
    now = datetime.now(UTC)
    rejected = Counter()
    selected = list(select_offers(board, games, now, rejected))
    history = histories({key[1] for key, _, _ in selected}, args.day, now) if selected else {}
    seen = {r["market_key"] for r in frozen_rows(args.directory, goblin=True)}
    records = []
    for key, offer, standard in selected:
        player_id, player, team, provider_game, game, start, stat = key
        event = games[game, start]
        market = f"board:{event}:{player_id}:{stat}"
        if market in seen:
            rejected["already frozen"] += 1
            continue
        rows = history.get((player, canonical_team_key(team, ALIASES), stat), [])
        forecast = forecast_prop(player, "NBA", stat, offer["line"], "Over", history=rows,
                                 game_time=start.isoformat(), team=team, game=offer["game"])
        if forecast.source != "verified_history_distribution" or forecast.sample_size < 5 or not 0 < forecast.probability < 100:
            rejected["insufficient verified history"] += 1
            continue
        predicted = datetime.now(UTC)
        if start <= predicted or (predicted - _time(offer["provider_offer_verified_at"])).total_seconds() > 300:
            rejected["late or stale"] += 1
            continue
        records.append(dict(market_key=market, espn_event_id=event, player=player, team=team,
            sport="NBA", stat=stat, direction="Over", line=offer["line"], standard_line=standard,
            game=offer["game"], model_version=forecast.model_version, platform="PrizePicks",
            line_offer_type="goblin", start=start.isoformat(), predicted_at=predicted.isoformat(),
            offer_id=offer["projection_id"], player_id=player_id, provider_game_id=provider_game,
            observed_at=offer["provider_offer_verified_at"], sample_size=forecast.sample_size,
            projection=forecast.projection, offset=GOBLIN_OFFSET, baseline=forecast.probability / 100,
            challenger=_probability({"probability": forecast.probability}, GOBLIN_OFFSET)))
        seen.add(market)
    frozen = datetime.now(UTC)
    records = [r for r in records if _time(r["start"]) > frozen]
    print("Selected:", len(selected), "Frozen:", len(records), "Excluded:", dict(rejected))
    if not records:
        return
    payload = dict(research_only=True, source="board", cutoff=FROZEN_CUTOFF.isoformat(),
                   frozen_at=frozen.isoformat(), records=records)
    raw = json.dumps(payload, indent=2, sort_keys=True, allow_nan=False).encode()
    path = args.directory / f"simlab-goblin-board-{args.day}-{frozen:%H%M%S%f}.json"
    with path.open("xb") as handle:
        handle.write(raw)
    path.with_suffix(".sha256").write_text(hashlib.sha256(raw).hexdigest())
    print(path, Counter((r["game"], r["stat"]) for r in records))


if __name__ == "__main__":
    main()
