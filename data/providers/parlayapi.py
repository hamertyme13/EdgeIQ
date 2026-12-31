"""Optional PrizePicks offer corroboration. Never import odds or infer card payouts."""
from __future__ import annotations

import os
import time
from collections import defaultdict
from datetime import UTC, datetime, timezone
from decimal import Decimal, InvalidOperation
from threading import Lock

from data.providers.cache import get_json, read_cached_json
from data.providers.statshawk import _ALIASES
from utils.entity_normalization import canonical_matchup_key, canonical_person_key
from utils.stat_normalization import stat_key

SPORTS = {"NBA": "basketball_nba", "NHL": "icehockey_nhl", "NFL": "americanfootball_nfl",
          "MLB": "baseball_mlb", "WNBA": "basketball_wnba"}
_LOCK = Lock()
_next_request = 0.0
_boards: dict[str, tuple[float, list]] = {}
_MAX_AGE = 300


def _fetch(sport: str) -> list:
    global _next_request
    key = os.getenv("PARLAY_API_KEY", "").strip()
    if not key or sport not in SPORTS:
        return []
    with _LOCK:
        now = time.monotonic()
        expires, rows = _boards.get(sport, (0, []))
        if now < expires:
            return rows
        url = f"https://parlay-api.com/v1/sports/{SPORTS[sport]}/props?bookmakers=prizepicks&limit=10000"
        saved = read_cached_json(url)
        if saved and saved.age_seconds < _MAX_AGE and isinstance(saved.data, list):
            _boards[sport] = (now + _MAX_AGE - saved.age_seconds, saved.data)
            return saved.data
        # Three credits per request. Limit the automatic check across sports.
        if now < _next_request:
            return []
        _next_request = now + 3 * 3600
        try:
            response = get_json(url, headers={"X-API-Key": key}, timeout=5, retries=0,
                                ttl_seconds=_MAX_AGE)
        except (RuntimeError, ValueError, OSError):
            return []
        if response.stale or not isinstance(response.data, list):
            return []
        rows = response.data
        _boards[sport] = (now + max(0, _MAX_AGE - response.age_seconds), rows)
        return rows


def _identity(row: dict, sport: str, *, external: bool) -> tuple | None:
    game = (f"{row.get('away_team') or ''}@{row.get('home_team') or ''}" if external else row.get("game"))
    matchup = canonical_matchup_key(game, _ALIASES.get(sport), sport=sport)
    player = canonical_person_key(row.get("player"))
    stat = stat_key(row.get("market") if external else row.get("stat"))
    if not player or not stat or matchup.count("@") != 1:
        return None
    try:
        line = Decimal(str(row.get("line")))
        start = datetime.fromisoformat(str(row.get("commence_time" if external else "game_time")).replace("Z", "+00:00"))
    except (InvalidOperation, ValueError):
        return None
    if not line.is_finite() or start.tzinfo is None:
        return None
    return (player, stat, matchup, line, start.astimezone(UTC))


def cross_check(offers: list[dict], rows: list, sport: str, *, now: datetime | None = None) -> list[dict]:
    now = now or datetime.now(UTC)
    matches = defaultdict(list)
    for row in rows:
        if not isinstance(row, dict) or row.get("bookmaker") != "prizepicks" or row.get("period") != "FULL":
            continue
        if row.get("sport_key") != SPORTS.get(sport):
            continue
        identity = _identity(row, sport, external=True)
        if not identity:
            continue
        try:
            observed = datetime.fromisoformat(str(row.get("last_observed") or row.get("last_update")).replace("Z", "+00:00"))
            age = (now - observed).total_seconds()
        except (ValueError, TypeError):
            continue
        if not -30 <= age <= _MAX_AGE or identity[-1] <= now:
            continue
        matches[identity[:-1]].append((identity[-1], row, observed))
    result = []
    for offer in offers:
        result.append(offer)
        if (offer.get("league") != sport or offer.get("stale") or offer.get("is_promo")
                or offer.get("platform", "PrizePicks") != "PrizePicks"):
            continue
        identity = _identity(offer, sport, external=False)
        if not identity or identity[-1] <= now:
            continue
        candidates = [(row, observed) for start, row, observed in matches.get(identity[:-1], ())
                      if abs((start - identity[-1]).total_seconds()) <= 15 * 60]
        if len(candidates) != 1:
            continue
        row, observed = candidates[0]
        kind = row.get("odds_type")
        sides = row.get("allowed_sides")
        if kind not in ("standard", "goblin", "demon") or not isinstance(sides, list) or not sides:
            continue
        if any(side not in ("over", "under") for side in sides):
            continue
        direct = offer.get("odds_type") or offer.get("line_offer_type")
        direct_sides = offer.get("allowed_directions")
        if direct_sides is None:
            direct_sides = ["Over", "Under"]
        allowed = [side for side in ("Over", "Under") if side.lower() in sides and side in direct_sides]
        if kind == "demon":
            allowed = [side for side in allowed if side == "Over"]
        if (direct and direct != kind) or not allowed:
            result[-1] = {**offer, "parlayapi_check": "conflict", "allowed_directions": []}
            continue
        checked = {**offer, "odds_type": kind, "line_offer_type": kind, "allowed_directions": allowed,
                   "adjusted_line": kind != "standard", "is_discounted_line": kind == "goblin",
                   "is_premium_line": kind == "demon",
                   "parlayapi_check": "matched", "parlayapi_observed_at": observed.isoformat()}
        if len(allowed) == 1:
            checked["direction"] = allowed[0]
        result[-1] = checked
    return result


def verify_offers(offers: list[dict], sport: str) -> list[dict]:
    rows = _fetch(sport)
    return cross_check(offers, rows, sport) if rows else offers
