"""Convert native SharpAPI pregame rows into research-only paired markets."""

from collections import defaultdict
from datetime import datetime, timedelta
from math import isfinite

from services.odds import prop_market_key
from services.offer_snapshot import parsed_utc
from utils.entity_normalization import canonical_person_key

SHARP_SOURCE = "SharpAPI"
SHARP_BOOKS = {"draftkings", "fanduel", "betmgm", "caesars"}
SHARP_MARKETS = {"player_points", "player_rebounds", "player_assists"}
_FRESHNESS = timedelta(minutes=5)


def sharp_event_for_offer(
    offer: dict, capture: dict, frozen_at: datetime, *, diagnostics: set[str] | None = None,
) -> dict | None:
    start = parsed_utc(offer.get("game_start"))
    observed = parsed_utc(capture.get("captured_at"))
    game = capture.get("espn_schedule") or {}
    checked = parsed_utc(game.get("observed_at"))
    if (not start or not observed or not checked or not checked <= observed <= frozen_at < start
            or frozen_at - checked > _FRESHNESS or game.get("state") != "pre"
            or game.get("source") != "espn" or game.get("sport") != "NBA"
            or game.get("provider_event_id") != offer.get("espn_game_id")
            or parsed_utc(game.get("game_time")) != start):
        return None
    event_ids = set()
    by_book = defaultdict(lambda: defaultdict(list))
    exact_sides = defaultdict(set)
    event = None
    for row in capture.get("rows") or []:
        identity = {
            "id": str(row.get("event_id") or ""), "sport_key": "basketball_nba",
            "commence_time": row.get("event_start_time"), "away_team": row.get("away_team"),
            "home_team": row.get("home_team"),
        }
        if (str(row.get("league") or "").lower() != "nba" or not identity["id"]
                or parsed_utc(identity["commence_time"]) != start
                or any(canonical_person_key(identity[k]) != canonical_person_key(game.get(k))
                       for k in ("away_team", "home_team"))):
            continue
        event_ids.add(identity["id"])
        event = identity
        book = str(row.get("sportsbook") or "").lower()
        updated = parsed_utc(row.get("price_updated_at"))
        side = row.get("selection_type")
        price = row.get("odds_american")
        line = row.get("line")
        if (book not in SHARP_BOOKS or row.get("market_type") != prop_market_key(offer.get("market"))
                or row.get("market_type") not in SHARP_MARKETS
                or row.get("is_live") is not False or row.get("is_active") is not True
                or row.get("is_main_line") is not True or row.get("is_stale_pregame_price") is not False
                or row.get("market_segment") not in (None, "", "full_game")
                or canonical_person_key(row.get("player_name")) != canonical_person_key(offer.get("player_key"))
                or type(line) not in (int, float) or not isfinite(line) or line != offer.get("line")
                or side not in ("over", "under") or type(price) is not int or abs(price) < 100
                or not row.get("player_id")):
            continue
        exact_sides[book, str(row["player_id"])].add(side)
        if not updated or not updated <= observed or frozen_at - updated > _FRESHNESS:
            continue
        by_book[book][side].append((updated, price, str(row["player_id"]), row["player_name"]))
    if len(event_ids) != 1 or not event:
        return None
    books = []
    for book, sides in by_book.items():
        over, under = set(sides["over"]), set(sides["under"])
        if len(over) != 1 or len(under) != 1:
            continue
        over_quote, under_quote = next(iter(over)), next(iter(under))
        if over_quote[2] != under_quote[2]:
            continue
        books.append({"key": book, "markets": [{
            "key": prop_market_key(offer["market"]),
            "last_update": min(over_quote[0], under_quote[0]).isoformat(),
            "outcomes": [{"name": side, "price": q[1], "description": q[3], "point": offer["line"]}
                         for side, q in (("Over", over_quote), ("Under", under_quote))],
        }]})
    if diagnostics is not None and not books and any(len(sides) == 2 for sides in exact_sides.values()):
        fresh_sides = defaultdict(set)
        for book, sides in by_book.items():
            for side, quotes in sides.items():
                for _, _, player_id, _ in quotes:
                    fresh_sides[book, player_id].add(side)
        if any(len(sides) == 2 for sides in fresh_sides.values()):
            diagnostics.add("conflicting_sharpapi_exact_line_prices")
        else:
            diagnostics.add("sharpapi_exact_pair_price_not_fresh")
    return event | {"bookmakers": books}
