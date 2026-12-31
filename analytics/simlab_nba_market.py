"""Match frozen NBA offers to pregame, exact-line no-vig evidence."""

from datetime import datetime, timedelta
from math import isfinite

from analytics.simlab_sharp_quotes import SHARP_SOURCE, sharp_event_for_offer
from services.odds import cached_player_prop_event, find_event, prop_market_key, summarize_player_prop_market
from services.offer_snapshot import parsed_utc
from utils.entity_normalization import canonical_person_key, canonical_team_key

_QUOTE_MAX_AGE = timedelta(minutes=5)
_OBSERVED_ODDS_OFFSET = timedelta(minutes=10)


def match_scheduled_odds_event(schedule: dict, events: list[dict], at: datetime) -> dict | None:
    """Join by ordered team identities; a later book time cannot extend the deadline."""
    start = parsed_utc(schedule.get("game_time"))
    observed = parsed_utc(schedule.get("observed_at"))
    if (schedule.get("source") != "espn" or schedule.get("sport") != "NBA"
            or schedule.get("state") != "pre" or not schedule.get("provider_event_id")
            or not start or not observed or not observed <= at < start or at - observed > _QUOTE_MAX_AGE):
        return None
    teams = tuple(canonical_team_key(schedule.get(side)) for side in ("away_team", "home_team"))
    if not all(teams) or teams[0] == teams[1]:
        return None
    candidates = []
    for event in events:
        offered = parsed_utc(event.get("commence_time"))
        event_teams = tuple(canonical_team_key(event.get(side)) for side in ("away_team", "home_team"))
        if event.get("sport_key") == "basketball_nba" and event_teams == teams and offered and abs(offered - start) < timedelta(hours=12):
            candidates.append((offered, event))
    if len(candidates) != 1:
        return None
    offered, event = candidates[0]
    return event if event.get("id") and offered - start in (timedelta(0), _OBSERVED_ODDS_OFFSET) else None


def _schedule_offset(offer: dict, capture: dict, event: dict, at: datetime) -> int | None:
    start = parsed_utc(offer.get("game_start"))
    odds_start = parsed_utc(event.get("commence_time"))
    if odds_start == start:
        return 0
    schedule = capture.get("espn_schedule")
    indexed = capture.get("odds_events")
    if not isinstance(schedule, dict) or not isinstance(indexed, list):
        return None
    observed = parsed_utc(schedule.get("observed_at"))
    quote_at = parsed_utc(capture.get("captured_at"))
    if (schedule.get("provider_event_id") != offer.get("espn_game_id")
            or parsed_utc(schedule.get("game_time")) != start
            or not observed or not quote_at or observed > quote_at):
        return None
    match = match_scheduled_odds_event(schedule, indexed, at)
    if not match or any(match.get(key) != event.get(key) for key in (
        "id", "sport_key", "away_team", "home_team",
    )) or parsed_utc(match.get("commence_time")) != odds_start:
        return None
    return int((odds_start - start).total_seconds() / 60)


def capture_cached_quotes(offers: list[dict], now: datetime) -> list[dict]:
    records = []
    seen = set()
    for offer in offers:
        start = parsed_utc(offer.get("game_start"))
        game_id = offer.get("espn_game_id")
        market = offer.get("market")
        if offer.get("kind") != "offer" or not start or start <= now or not game_id or not market:
            continue
        key = (game_id, start, market)
        if key in seen:
            continue
        seen.add(key)
        cached = cached_player_prop_event("NBA", offer.get("game") or "", market, game_time=start.isoformat())
        if cached is None or cached.stale or not isinstance(cached.data, dict):
            continue
        captured_at = parsed_utc(cached.verified_at)
        if captured_at and timedelta(0) <= now - captured_at <= _QUOTE_MAX_AGE:
            records.append({
                "kind": "sportsbook_event", "source": "The Odds API",
                "espn_game_id": game_id, "captured_at": cached.verified_at, "event": cached.data,
            })
    return records


def no_vig_evidence(offer: dict, captures: list[dict], frozen_at: datetime) -> tuple[dict | None, str]:
    line = offer.get("line")
    if type(line) not in (int, float) or not isfinite(line) or line < 0 or line % 1 != 0.5:
        return None, "not_a_half_point_line"
    start = parsed_utc(offer.get("game_start"))
    offer_captured = parsed_utc(offer.get("captured_at"))
    player = canonical_person_key(offer.get("player_key"))
    market = prop_market_key(offer.get("market"))
    if not start or not offer_captured or not offer.get("espn_game_id") or not player or not market:
        return None, "missing_exact_market_identity"
    if not offer_captured <= frozen_at < start or frozen_at - offer_captured > _QUOTE_MAX_AGE:
        return None, "offer_outside_capture_window"
    sources = []
    diagnostics: set[str] = set()
    for capture in captures:
        quote_at = parsed_utc(capture.get("captured_at"))
        provider = capture.get("source")
        if (
            capture.get("kind") != "sportsbook_event" or provider not in {"The Odds API", SHARP_SOURCE}
            or str(capture.get("espn_game_id") or "") != str(offer.get("espn_game_id") or "")
            or not quote_at or not quote_at <= frozen_at < start
            or frozen_at - quote_at > _QUOTE_MAX_AGE
        ):
            continue
        capture_diagnostics: set[str] = set()
        event = (sharp_event_for_offer(offer, capture, frozen_at, diagnostics=capture_diagnostics)
                 if provider == SHARP_SOURCE else capture.get("event"))
        if (
            not isinstance(event, dict) or not event.get("id") or event.get("sport_key") != "basketball_nba"
            or not find_event(offer.get("game") or "", "NBA", [event], game_time=start.isoformat())
        ):
            continue
        offset = _schedule_offset(offer, capture, event, frozen_at)
        if offset is None:
            continue
        diagnostics.update(capture_diagnostics)
        books = _fresh_books(event, market, player, line, frozen_at, quote_at)
        if not books:
            continue
        summary = summarize_player_prop_market(
            {**event, "bookmakers": books}, player=player, stat=offer["market"], line=line,
        )
        if summary["available"] and summary["timestamped_book_count"] == summary["book_count"]:
            sources.append((quote_at, summary | {"source": provider, "schedule_offset_minutes": offset,
                                                 "odds_start": event["commence_time"]}))
    if not sources:
        for reason in ("conflicting_sharpapi_exact_line_prices", "sharpapi_exact_pair_price_not_fresh"):
            if reason in diagnostics:
                return None, reason
        return None, "no_fresh_paired_exact_line_prices"
    latest = max(quoted_at for quoted_at, _ in sources)
    latest_matches = [summary for quoted_at, summary in sources if quoted_at == latest]
    chosen = latest_matches[0]
    if any(other != chosen for other in latest_matches):
        return None, "conflicting_market_captures"
    return {
        "source": chosen["source"], "event_id": chosen["event"]["event_id"],
        "captured_at": latest.isoformat(), "oldest_quote_at": chosen["oldest_update"],
        "book_count": chosen["book_count"], "books": chosen["books"],
        "schedule_offset_minutes": chosen["schedule_offset_minutes"],
        "odds_start": chosen["odds_start"],
        "over_probability": chosen["over_probability"], "under_probability": chosen["under_probability"],
    }, ""


def _fresh_books(
    event: dict, market: str, player: str, line: float, frozen_at: datetime, captured_at: datetime,
) -> list[dict]:
    books = event.get("bookmakers") or []
    accepted = []
    for book in books:
        key = book.get("key")
        if not key or sum(other.get("key") == key for other in books) != 1:
            continue
        markets = [row for row in book.get("markets") or [] if row.get("key") == market]
        if len(markets) != 1:
            continue
        quoted_at = parsed_utc(markets[0].get("last_update"))
        if not quoted_at or quoted_at > captured_at or frozen_at - quoted_at > _QUOTE_MAX_AGE:
            continue
        pair = {}
        for outcome in markets[0].get("outcomes") or []:
            if canonical_person_key(outcome.get("description")) != player or outcome.get("point") != line:
                continue
            side = str(outcome.get("name") or "").strip().lower()
            price = outcome.get("price")
            if side not in {"over", "under"}:
                continue
            if type(price) is not int or abs(price) < 100 or side in pair:
                break
            pair[side] = outcome
        else:
            if pair.keys() == {"over", "under"}:
                accepted.append({**book, "markets": [{**markets[0], "outcomes": list(pair.values())}]})
    return accepted
