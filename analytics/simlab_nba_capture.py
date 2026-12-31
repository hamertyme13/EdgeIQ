"""Validate prospective NBA evidence before writing a research artifact."""

from collections import defaultdict
from datetime import datetime
from math import isfinite

from analytics.simlab_nba import NBA_COUNT_MARKETS
from services.offer_snapshot import OFFER_EVIDENCE_TTL, canonical_offer, offer_fingerprint, parsed_utc
from utils.entity_normalization import canonical_matchup_key

_NBA_MATCHUP_ALIASES = {"NO": "NOP", "NY": "NYK", "SA": "SAS", "UTAH": "UTA", "WSH": "WAS"}
_OPPORTUNITY_KEYS = ("field_goal_attempts", "free_throw_attempts", "turnovers")


def nba_opponent(game: object, team: object) -> str:
    matchup = canonical_matchup_key(game, _NBA_MATCHUP_ALIASES).split("@")
    team_key = str(team or "").strip().upper()
    team_key = _NBA_MATCHUP_ALIASES.get(team_key, team_key)
    if len(matchup) != 2 or not all(matchup) or matchup[0] == matchup[1] or team_key not in matchup:
        return ""
    return matchup[1 - matchup.index(team_key)]


def attach_box_score_usage(record: dict, totals: object) -> None:
    """Attach a minutes-normalized share of the team's offensive plays."""
    player = record.get("offensive_opportunity")
    minutes = record.get("minutes")
    if not player or not isinstance(totals, dict) or not totals.get("team_id"):
        return
    elapsed = totals.get("game_minutes")
    if (type(elapsed) is not int or elapsed not in range(48, 69, 5)
            or type(minutes) not in (int, float) or not 0 < minutes <= elapsed
            or not all(type(totals.get(key)) is int and player[key] <= totals[key] <= 200
                       for key in _OPPORTUNITY_KEYS)):
        return
    shots, free_throws, turnovers = _OPPORTUNITY_KEYS
    team_plays = totals[shots] + 0.44 * totals[free_throws] + totals[turnovers]
    if not team_plays:
        return
    player_plays = player[shots] + 0.44 * player[free_throws] + player[turnovers]
    usage = (player_plays / team_plays) * (elapsed / minutes)
    if 0 <= usage <= 1:
        record["team_offensive_opportunity"] = dict(totals)
        record["box_score_usage_pct"] = round(usage * 100, 4)


def offer_rejection(row: dict, captured_at: datetime) -> str | None:
    if captured_at.utcoffset() is None:
        raise ValueError("Capture time must include a timezone.")
    start = parsed_utc(row.get("game_start"))
    observed = parsed_utc(row.get("last_observed_at"))
    expires = parsed_utc(row.get("expires_at"))
    market = str(row.get("stat") or "").lower()
    line = row.get("line")
    if row.get("sport") != "NBA" or market not in NBA_COUNT_MARKETS:
        return "unsupported market"
    if not start or not observed or not expires:
        return "missing or invalid timestamps"
    if start <= captured_at:
        return "game already started"
    if expires <= captured_at:
        return "offer expired"
    if observed > captured_at:
        return "observation is in the future"
    if not all(row.get(key) for key in ("snapshot_id", "provider", "provider_offer_id",
                                       "provider_player_id", "provider_event_id")):
        return "missing provider identity"
    if type(line) not in (int, float) or not isfinite(line) or line < 0:
        return "invalid line"
    return None


def freeze_offer(row: dict, captured_at: datetime) -> dict | None:
    if offer_rejection(row, captured_at):
        return None
    start = parsed_utc(row["game_start"])
    observed = parsed_utc(row["last_observed_at"])
    return {
        "kind": "offer", "source": row["provider"], "snapshot_id": row["snapshot_id"],
        "offer_id": row["provider_offer_id"], "player_id": row["provider_player_id"],
        "game_id": row["provider_event_id"], "market": row["stat"].lower(), "line": row["line"],
        "game": row.get("game") or "",
        "player_key": row.get("player_key") or "",
        "game_start": start.isoformat(), "observed_at": observed.isoformat(),
        "captured_at": captured_at.isoformat(),
    }


def freeze_prizepicks_board(rows: list[dict], captured_at: datetime) -> list[dict]:
    """Capture fresh standard NBA markets without writing to the app database."""
    by_market: dict[tuple, dict[tuple, dict]] = defaultdict(dict)
    for row in rows:
        if (row.get("league") != "NBA" or row.get("status") != "pre_game"
                or row.get("odds_type") != "standard" or row.get("stale") is not False
                or row.get("is_promo") or row.get("flash_sale_line") is not None):
            continue
        observed = parsed_utc(row.get("provider_offer_verified_at"))
        if not observed:
            continue
        raw = row | {"provider": "PrizePicks"}
        offer = canonical_offer(raw)
        fingerprint = offer_fingerprint(raw)
        if not offer or not fingerprint:
            continue
        record = freeze_offer(offer | {
            "snapshot_id": fingerprint, "last_observed_at": observed.isoformat(),
            "expires_at": (observed + OFFER_EVIDENCE_TTL).isoformat(),
        }, captured_at)
        opponent = nba_opponent(row.get("game"), row.get("team"))
        if record and opponent:
            key = (record["game_id"], record["player_id"], record["market"])
            terms = (record["line"], record["game_start"], opponent)
            previous = by_market[key].get(terms)
            adjusted_odds = bool(row.get("adjusted_odds"))
            if previous is None or (adjusted_odds, fingerprint) < (previous["adjusted_odds"], previous["snapshot_id"]):
                by_market[key][terms] = record | {"opponent": opponent, "adjusted_odds": adjusted_odds}
    return [next(iter(market.values())) for _, market in sorted(by_market.items()) if len(market) == 1]


def freeze_espn_final(row: dict, captured_at: datetime) -> dict | None:
    if captured_at.utcoffset() is None:
        raise ValueError("Capture time must include a timezone.")
    start = parsed_utc(row.get("game_time"))
    market = str(row.get("stat") or "").lower()
    actual = row.get("actual")
    if (row.get("sport") != "NBA" or row.get("source") != "espn" or row.get("status") != "played"
            or market not in NBA_COUNT_MARKETS or not start or start >= captured_at
            or not row.get("provider_player_id") or not row.get("provider_event_id")
            or type(actual) not in (int, float) or not isfinite(actual)
            or not 0 <= actual <= 100 or actual != int(actual)):
        return None
    record = {
        "kind": "final", "source": "espn", "player_id": str(row["provider_player_id"]),
        "game_id": str(row["provider_event_id"]), "market": market, "value": int(actual),
        "game_start": start.isoformat(), "available_at": captured_at.isoformat(),
    }
    opponent = nba_opponent(row.get("game"), row.get("team"))
    if opponent:
        record["opponent"] = opponent
    if row.get("season_type"):
        record["season_type"] = row["season_type"]
    opportunity = row.get("offensive_opportunity")
    keys = {"field_goal_attempts", "free_throw_attempts", "turnovers"}
    if isinstance(opportunity, dict) and opportunity.keys() == keys and all(
        type(value) is int and 0 <= value <= 99 for value in opportunity.values()
    ):
        record["offensive_opportunity"] = dict(opportunity)
    return record


def match_espn_identity(offer: dict, player_links: list[dict], games: list[dict]) -> dict | None:
    """Require an explicit player-ID link and a unique, exact scheduled matchup."""
    identity, _ = resolve_espn_identity(offer, player_links, games)
    return identity


def resolve_espn_identity(
    offer: dict, player_links: list[dict], games: list[dict],
) -> tuple[dict | None, str | None]:
    ids = {
        str(link["espn_player_id"]) for link in player_links
        if str(link.get("provider") or "").casefold() == str(offer.get("source") or "").casefold()
        and link.get("provider_player_id") == offer.get("player_id") and link.get("espn_player_id")
    }
    start = parsed_utc(offer.get("game_start"))
    matchup = canonical_matchup_key(offer.get("game"), _NBA_MATCHUP_ALIASES)
    if not ids:
        return None, "missing_player_link"
    if len(ids) != 1:
        return None, "ambiguous_player_link"
    if not start or "@" not in matchup:
        return None, "incomplete_offer_schedule"
    event_ids = {
        str(game["provider_event_id"]) for game in games
        if game.get("sport") == "NBA" and game.get("source") == "espn" and game.get("provider_event_id")
        and parsed_utc(game.get("game_time")) == start
        and canonical_matchup_key(game.get("game"), _NBA_MATCHUP_ALIASES) == matchup
    }
    if not event_ids:
        return None, "no_exact_schedule_match"
    if len(event_ids) != 1:
        return None, "ambiguous_schedule_match"
    return {"espn_player_id": next(iter(ids)), "espn_game_id": next(iter(event_ids))}, None
