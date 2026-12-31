from __future__ import annotations

import time
from collections.abc import Callable
from copy import deepcopy
from math import isfinite

from data.providers import pandascore, sleeper
from services.recommendation_alignment import align_offers, shared_picks
from utils.entity_normalization import canonical_matchup_key, canonical_person_key
from utils.market_validation import is_supported_full_game_stat
from utils.platforms import canonical_platform, maximum_entry_legs
from utils.sports import ESPORT_SPORTS as _ESPORT_SPORTS
from utils.stat_normalization import canonical_stat_label, stat_key
from utils.ttl_cache import TTLMap


class RecommendationRequestError(ValueError):
    pass


_ENTRY_GENERATOR_CACHE: TTLMap[tuple, dict] = TTLMap(max_size=64)
_ENTRY_GENERATOR_TTL_SECONDS = 45.0


def _generator_game_key(prop: dict) -> str:
    matchup = canonical_matchup_key(prop.get("game"))
    if matchup.count("@") != 1 or not prop.get("game_time"):
        return ""
    sport = str(prop.get("league") or prop.get("sport") or "").strip().upper()
    return f"{sport}|{matchup}" if sport else ""


def _generator_line_allowed(prop: dict, line_mode: str) -> bool:
    if prop.get("parlayapi_check") == "conflict":
        return False
    offer_type = str(prop.get("line_offer_type") or prop.get("odds_type") or "standard").strip().lower()
    if line_mode == "mixed":
        return offer_type in {"goblin", "demon"}
    if offer_type != line_mode:
        return False
    if line_mode != "standard":
        return True
    # A posted standard threshold can carry adjusted pricing without being a Goblin or Demon.
    return not (
        any(prop.get(flag) for flag in ("adjusted_line", "is_discounted_line", "is_premium_line", "is_promo"))
        or prop.get("flash_sale_line") is not None
        or (prop.get("adjusted_odds") and not (
            (prop.get("line_offer_type") or prop.get("odds_type")) and _generator_offer_id(prop)
        ))
    )


def _generator_offer_id(prop: dict) -> str:
    return str(prop.get("provider_offer_id") or prop.get("projection_id") or prop.get("offer_id") or "")


def filter_ask_entry_offers(props: list[dict], game_keys: set[str], standard_only: bool) -> list[dict]:
    return [
        prop for prop in props
        if (not game_keys or _generator_game_key(prop) in game_keys)
        and (not standard_only or _generator_line_allowed(prop, "standard"))
    ]


def generator_games_payload(
    sport: str,
    platform: str,
    *,
    fetch_props: Callable[[str, str | None], list[dict]],
    props_by_platform: Callable[[str, list[dict]], list[tuple]],
    line_mode: str = "",
    direction: str = "Both",
    stat: str = "",
) -> dict:
    """List only today's identifiable matchups with usable provider offers."""
    sport_filter = _sport_filter(sport)
    candidates = fetch_props(platform, sport_filter)
    if line_mode:
        candidates = [prop for prop in candidates if _generator_line_allowed(prop, line_mode)]
    if direction in {"Over", "Under"}:
        candidates = [prop for prop in candidates
                      if direction in (prop.get("allowed_directions") or ("Over", "Under"))
                      and (direction != "Under" or str(prop.get("line_offer_type") or prop.get("odds_type") or "").lower() != "demon")]
    grouped = props_by_platform(platform, candidates)
    selected_stat = stat_key(stat)
    available_stats: set[str] = set()
    pool_source = (
        "briefing_preview" if any(row.get("_generator_pool_source") == "briefing_preview" for row in candidates)
        else "saved_provider_board" if any(row.get("_generator_pool_source") == "saved_provider_board" for row in candidates)
        else "provider_cache" if candidates else "unavailable"
    )
    games: dict[str, dict] = {}
    players_by_game: dict[str, set[str]] = {}
    supported_by_game: dict[str, set[str]] = {}
    supported_players: set[str] = set()
    supported_offers = 0
    for _, props in grouped:
        for prop in props:
            key = _generator_game_key(prop)
            if not key:
                continue
            label = canonical_stat_label(prop.get("stat"))
            player = canonical_person_key(prop.get("player"))
            supported = bool(player and prop.get("line") is not None and is_supported_full_game_stat(label))
            if supported:
                available_stats.add(label)
            if selected_stat and stat_key(label) != selected_stat:
                continue
            game = games.setdefault(key, {
                "key": key,
                "game": str(prop.get("game") or ""),
                "sport": str(prop.get("league") or prop.get("sport") or "").upper(),
                "game_time": str(prop.get("game_time") or ""),
                "prop_count": 0,
                "supported_offer_count": 0,
            })
            game["prop_count"] += 1
            if player:
                players_by_game.setdefault(key, set()).add(player)
                if supported:
                    identity = f"{game['sport']}|{player}"
                    supported_players.add(identity)
                    supported_by_game.setdefault(key, set()).add(identity)
                    supported_offers += 1
                    game["supported_offer_count"] += 1
    for key, game in games.items():
        game["player_count"] = len(players_by_game.get(key, set()))
        game["supported_player_keys"] = sorted(supported_by_game.get(key, set()))
        game["supported_player_count"] = len(game["supported_player_keys"])
    return {"games": sorted(games.values(), key=lambda row: (row["game_time"], row["game"])),
            "available_stats": sorted(available_stats),
            "platform": platform, "sport": sport_filter or "All Sports", "pool_source": pool_source,
            "coverage": {"supported_offers": supported_offers, "unique_players": len(supported_players)},
            "board_saved_at": max((str(row.get("provider_board_saved_at") or "") for row in candidates), default=""),
            "unsupported_listed_offer_count": sum(game["prop_count"] for game in games.values()) - supported_offers,
            "unlisted_offer_count": sum(
                not selected_stat or stat_key(row.get("stat")) == selected_stat for row in candidates
            ) - sum(game["prop_count"] for game in games.values())}


def builder_offers_payload(
    sport: str,
    platform: str,
    player: str,
    *,
    fetch_props: Callable[[str, str | None], list[dict]],
) -> dict:
    """Offer the selected player's cached full-game markets without fetching providers."""
    sport_filter = _sport_filter(sport)
    player_key = canonical_person_key(player)
    if not sport_filter or not player_key or len(player) > 100:
        raise RecommendationRequestError("Choose a sport and enter a player name first.")
    selected: list[dict] = []
    seen: set[tuple] = set()
    for prop in fetch_props(platform, sport_filter):
        if str(prop.get("league") or prop.get("sport") or "").strip().upper() != sport_filter:
            continue
        if canonical_platform(prop.get("platform") or platform) != canonical_platform(platform):
            continue
        if canonical_person_key(prop.get("player")) != player_key:
            continue
        if prop.get("parlayapi_check") == "conflict":
            continue
        if not _generator_game_key(prop) or prop.get("line") is None or not is_supported_full_game_stat(prop.get("stat")):
            continue
        key = (
            _generator_game_key(prop), str(prop.get("stat") or "").casefold(),
            str(prop.get("line")), str(prop.get("direction") or "Over").casefold(),
            str(prop.get("line_offer_type") or prop.get("odds_type") or "standard").casefold(),
        )
        if key in seen:
            continue
        seen.add(key)
        selected.append({**prop, "platform": canonical_platform(platform)})
    selected.sort(key=lambda row: (
        str(row.get("line_offer_type") or row.get("odds_type") or "standard").lower() != "standard",
        str(row.get("game_time") or ""), str(row.get("stat") or ""), float(row.get("line") or 0),
    ))
    return {"offers": selected[:30], "count": len(selected), "sport": sport_filter, "platform": platform,
            "message": "Choose a posted offer or enter a custom line. Analysis checks tracking; confirm availability in the sportsbook before saving."}


def top_props_payload(
    platform: str,
    sport: str,
    limit: int,
    *,
    fetch_props: Callable[[str, str | None], list[dict]],
    top_by_sport: Callable[[list[dict], int, str | None], list[dict]],
) -> dict:
    sport_filter = _sport_filter(sport)
    props = fetch_props(platform, sport_filter)
    props.sort(key=lambda prop: prop.get("trending_count", 0), reverse=True)
    return {
        "props": top_by_sport(props, limit, sport_filter),
        "platform": platform,
        "sport": sport,
        "per_sport_limit": limit,
        "end_to_end_only": True,
        "settlement_provider": "ESPN official box score",
    }


def trending_props_payload(
    platform: str,
    sport: str,
    limit: int,
    *,
    fetch_props: Callable[[str, str | None], list[dict]],
    analyze_prop: Callable[[dict], dict],
    end_to_end_eligibility: Callable[[dict], dict],
) -> dict:
    """Return a small, fully analyzed market-interest shortlist."""
    sport_filter = _sport_filter(sport)
    props = fetch_props(platform, sport_filter)
    requested_limit = max(1, min(int(limit), 15))
    candidate_limit = max(30, requested_limit * 2)
    eligible: list[dict] = []
    seen_offers: set[tuple] = set()
    excluded = 0
    for raw in props:
        offer_type = str(raw.get("line_offer_type") or raw.get("odds_type") or "standard").lower()
        if str(raw.get("platform") or platform).strip().lower() == "prizepicks" and (
            raw.get("is_premium_line") or offer_type == "demon"
        ):
            raw = {**raw, "direction": "Over", "allowed_directions": ["Over"]}
        eligibility = end_to_end_eligibility(raw)
        research_only = sport_filter in _ESPORT_SPORTS and bool(raw.get("research_only"))
        if not eligibility.get("eligible") and not research_only:
            excluded += 1
            continue
        if research_only:
            raw = {
                **raw,
                "research_only": True,
                "settlement_reason": (eligibility.get("reasons") or [
                    "A verified esports result source is not connected."
                ])[0],
            }
        market = (
            canonical_person_key(raw.get("player")),
            str(raw.get("stat") or "").strip().lower(),
            str(raw.get("game") or "").strip().lower(),
            str(raw.get("platform") or platform).strip().lower(),
        )
        offer = (*market, str(raw.get("line") or ""), offer_type)
        if not market[0] or offer in seen_offers:
            continue
        seen_offers.add(offer)
        eligible.append(raw)

    eligible.sort(key=_trending_prefilter_key, reverse=True)
    candidates: list[dict] = []
    variant_counts: dict[tuple, int] = {}
    player_counts: dict[tuple[str, str], int] = {}
    for raw in eligible:
        market = _trending_market_key(raw, platform)
        player = (str(raw.get("sport") or raw.get("league") or "").upper(), market[0])
        if variant_counts.get(market, 0) >= 2 or player_counts.get(player, 0) >= 2:
            continue
        variant_counts[market] = variant_counts.get(market, 0) + 1
        player_counts[player] = player_counts.get(player, 0) + 1
        candidates.append(raw)
        if len(candidates) >= candidate_limit:
            break
    analyzed_rows: list[dict] = []
    for raw in candidates:
        if raw.get("research_only"):
            activity_score = min(100.0, max(0.0, float(raw.get("trending_count") or 0)) / 1000.0)
            analyzed_rows.append({
                **raw,
                "direction": raw.get("direction") or "Over",
                "allowed_directions": raw.get("allowed_directions", ["Over", "Under"]),
                "projection": None,
                "confidence": None,
                "grade": "Watch",
                "grade_score": round(activity_score, 1),
                "grade_components": None,
                "grade_capped": False,
                "data_quality": {"label": "Provider market", "score": 0, "flags": ["Final stats source needed"]},
                "data_strength": ["Provider-backed", "Final stats unavailable"],
                "history_sample": 0,
                "forecast_paid_eligible": False,
                "end_to_end_confirmed": False,
                "settlement_provider": "Not connected",
            })
            continue
        analyzed = analyze_prop(raw)
        confidence = float(analyzed.get("confidence") or 0.0)
        quality_score = float((analyzed.get("data_quality") or {}).get("score") or 0.0)
        history = analyzed.get("hit_rate") or {}
        history_sample = min(20, int(history.get("sample_size") or 0))
        history_score = min(100.0, history_sample * 5.0)
        forecast_score = 100.0 if analyzed.get("forecast_paid_eligible") else 40.0
        activity_score = min(100.0, max(0.0, float(raw.get("trending_count") or 0)) / 1000.0)
        grade_components = {
            "model_confidence": round(confidence * 0.45, 1),
            "data_quality": round(quality_score * 0.30, 1),
            "history": round(history_score * 0.12, 1),
            "forecast_evidence": round(forecast_score * 0.08, 1),
            "market_activity": round(activity_score * 0.05, 1),
        }
        grade_score = (
            confidence * 0.45
            + quality_score * 0.30
            + history_score * 0.12
            + forecast_score * 0.08
            + activity_score * 0.05
        )
        grade_capped = not analyzed.get("forecast_paid_eligible") and grade_score > 69.9
        if not analyzed.get("forecast_paid_eligible"):
            grade_score = min(grade_score, 69.9)
        grade = "A" if grade_score >= 80 else "B" if grade_score >= 70 else "C" if grade_score >= 58 else "D"
        analyzed_rows.append({
            **raw,
            "direction": analyzed.get("direction") or raw.get("direction") or "Over",
            "projection": analyzed.get("projection"),
            "confidence": round(confidence, 1),
            "grade": grade,
            "grade_score": round(grade_score, 1),
            "grade_components": grade_components,
            "grade_capped": grade_capped,
            "data_quality": analyzed.get("data_quality") or {},
            "data_strength": analyzed.get("data_strength") or [],
            "history_sample": history_sample,
            "forecast_paid_eligible": bool(analyzed.get("forecast_paid_eligible")),
            "end_to_end_confirmed": True,
            "settlement_provider": eligibility.get("provider") or "ESPN official box score",
        })

    analyzed_rows.sort(
        key=lambda row: (
            float(row.get("grade_score") or 0.0),
            float(row.get("confidence") or 0.0),
            float((row.get("data_quality") or {}).get("score") or 0.0),
            int(str(row.get("line_offer_type") or row.get("odds_type") or "standard").lower() == "standard"),
            int(row.get("trending_count") or 0),
        ),
        reverse=True,
    )
    selected: list[dict] = []
    selected_markets: set[tuple] = set()
    selected_players: set[tuple[str, str]] = set()
    for row in analyzed_rows:
        market = _trending_market_key(row, platform)
        player_key = (str(row.get("sport") or row.get("league") or "").upper(), market[0])
        if market in selected_markets or player_key in selected_players:
            continue
        selected_markets.add(market)
        selected_players.add(player_key)
        selected.append(row)
        if len(selected) >= requested_limit:
            break
    for rank, row in enumerate(selected, start=1):
        row["rank"] = rank
    research_mode = sport_filter in _ESPORT_SPORTS and any(row.get("research_only") for row in selected)
    return {
        "props": selected,
        "platform": platform,
        "sport": sport,
        "count": len(selected),
        "evaluated_count": len(candidates),
        "eligible_count": len(eligible),
        "excluded": excluded,
        "mode": "provider_market_research" if research_mode else "graded_shortlist",
        "research_only": research_mode,
        "note": (
            f"Showing {len(selected)} live gaming markets for research. Automatic projections, paid recommendations, and settlement stay off until a verified esports results source is connected."
            if research_mode
            else f"Top {len(selected)} graded props from {len(candidates)} fully analyzed candidates. Verify live lines before entry."
        ),
    }


def _trending_market_key(prop: dict, platform: str) -> tuple[str, str, str, str]:
    return (
        canonical_person_key(prop.get("player")),
        str(prop.get("stat") or "").strip().lower(),
        str(prop.get("game") or "").strip().lower(),
        str(prop.get("platform") or platform).strip().lower(),
    )


def _trending_prefilter_key(prop: dict) -> tuple[int, int, float, int]:
    return (
        int(prop.get("projection") not in (None, "")),
        int(bool(prop.get("game_time"))),
        float(prop.get("source_score") or 0.0),
        int(prop.get("trending_count") or 0),
    )


def dashboard_parlay_payload(
    platform: str,
    sport: str,
    *,
    recommended_parlay: Callable[[str, str | None], object | None],
    serialize_suggestion: Callable[[object], dict],
) -> dict:
    suggestion = recommended_parlay(platform, _sport_filter(sport))
    return {
        "suggestion": serialize_suggestion(suggestion) if suggestion else None,
        "platform": platform,
        "sport": sport,
    }


def cached_command_center_payload(
    platform: str,
    sport: str,
    refresh: bool,
    *,
    cache: TTLMap[tuple, dict],
    ttl_seconds: float,
    canonical_platform: Callable[[str], str],
    selected_platforms: Callable[[str], list[str]],
    fetcher_token: Callable[[str], object],
    fetch_props_token: object,
    payload_token: object,
    build_payload: Callable[[str, str | None], dict],
) -> dict:
    sport_filter = _sport_filter(sport)
    cache_key = (
        canonical_platform(platform),
        sport_filter or "ALL",
        fetch_props_token,
        payload_token,
        tuple((canonical_platform(name), fetcher_token(name)) for name in selected_platforms(platform)),
    )
    cached = cache.get(cache_key)
    if not refresh and cached is not None:
        return cached
    payload = build_payload(platform, sport_filter)
    cache.set(cache_key, payload, ttl=ttl_seconds)
    return payload


def entry_suggestions_payload(
    sport: str,
    platform: str,
    leg_count: int,
    *,
    canonical_platform: Callable[[str], str],
    entry_platforms: set[str],
    cached_briefing: Callable[[str, str | None], dict],
    fetch_props: Callable[[str, str | None], list[dict]],
    props_by_platform: Callable[[str, list[dict]], list[tuple]],
    mixed_risk: Callable[[list[dict], str, object], list],
    suggest: Callable[..., list],
    serialize_suggestion: Callable[[object], dict],
    avoid_prop_keys: set[str] | None = None,
    direction_filter: str = "Both",
    game_key: str = "",
    prefer_broad_pool: bool = False,
    line_mode: str = "standard",
    min_leg_confidence: float = 0,
    stat: str = "",
    displayed_briefing: dict | None = None,
) -> dict:
    started = time.perf_counter()
    sport_filter = _sport_filter(sport)
    entry_platform = canonical_platform(platform)
    if entry_platform not in entry_platforms and entry_platform != "Both":
        entry_platform = "PrizePicks"
    maximum_legs = _maximum_legs(entry_platform)
    if leg_count < 2 or leg_count > maximum_legs:
        raise RecommendationRequestError(
            f"{entry_platform} entries support between 2 and {maximum_legs} legs."
        )
    if direction_filter not in {"Both", "Over", "Under"}:
        raise RecommendationRequestError("Choose Both, Over, or Under for the direction filter.")
    if not 0 <= min_leg_confidence <= 100:
        raise RecommendationRequestError("Minimum leg confidence must be between 0 and 100.")
    if line_mode not in {"standard", "goblin", "demon", "mixed"} or (line_mode != "standard" and entry_platform != "PrizePicks"):
        raise RecommendationRequestError("Choose a valid PrizePicks line type.")
    if line_mode in {"demon", "mixed"} and direction_filter == "Under":
        raise RecommendationRequestError("Demon lines are Over only. Choose Overs or Both.")

    selected_stat = stat_key(stat)

    def filter_offers(rows: list[dict]) -> list[dict]:
        if selected_stat:
            rows = [row for row in rows if stat_key(row.get("stat")) == selected_stat]
        if entry_platform != "PrizePicks":
            return rows
        return [row for row in rows if _generator_line_allowed(row, line_mode)]
    selected_game_keys = {key.strip() for key in game_key.split(",") if key.strip()}
    if len(selected_game_keys) > 64 or len(game_key) > 8192 or any(len(key) > 160 for key in selected_game_keys):
        raise RecommendationRequestError("Choose up to 64 games from today's available matchups.")
    if entry_platform == "Sleeper" and not sleeper.public_api_status()["props_configured"]:
        return {
            "suggestions": [],
            "mode": "sleeper_feed_unavailable",
            "platform": entry_platform,
            "sport": sport_filter,
            "leg_count": leg_count,
            "maximum_legs": maximum_legs,
            "message": (
                "Sleeper's public API provides NFL player and trend context, but not current Pick'em lines. "
                "Configure EDGEIQ_SLEEPER_PROPS_URL or EDGEIQ_SLEEPER_PROPS_FILE with a current line feed "
                "before EdgeIQ builds Sleeper cards. This prevents recommendations from using invented or stale offers."
            ),
            "performance": {
                "cache_hit": False,
                "generation_ms": round((time.perf_counter() - started) * 1000.0, 1),
                "source": "provider_configuration",
            },
        }
    if sport_filter in _ESPORT_SPORTS and (
        sport_filter not in pandascore.supported_sports() or not pandascore.configured()
    ):
        return {
            "suggestions": [],
            "mode": "esports_research_only",
            "platform": entry_platform,
            "sport": sport_filter,
            "leg_count": leg_count,
            "maximum_legs": maximum_legs,
            "message": (
                f"{sport_filter} markets are available in Trending Props for live provider research. "
                "Entry generation remains off until EdgeIQ can verify player results automatically, preventing stuck entries and unmeasured recommendations."
            ),
            "performance": {
                "cache_hit": False,
                "generation_ms": round((time.perf_counter() - started) * 1000.0, 1),
                "source": "provider_market_research",
            },
        }
    briefing = cached_briefing(entry_platform, sport_filter)
    raw_props = _briefing_generator_props(briefing, entry_platform, sport_filter)
    picks = shared_picks(briefing)
    if not raw_props and sport_filter:
        fallback = cached_briefing(entry_platform, None)
        raw_props = _briefing_generator_props(fallback, entry_platform, sport_filter)
        picks = shared_picks(fallback)
    if displayed_briefing:
        picks.update(shared_picks(displayed_briefing))
    if selected_game_keys:
        raw_props = [prop for prop in raw_props if _generator_game_key(prop) in selected_game_keys]
    raw_props = filter_offers(raw_props)
    source = "daily_briefing_snapshot"
    live_props: list[dict] | None = None
    coverage_target = leg_count * 5 if prefer_broad_pool else leg_count
    if line_mode != "standard" or selected_game_keys or _distinct_player_count(raw_props) < coverage_target:
        live_props = filter_offers(fetch_props(entry_platform, sport_filter))
        if selected_game_keys:
            live_props = [prop for prop in live_props if _generator_game_key(prop) in selected_game_keys]
        if prefer_broad_pool and not selected_game_keys:
            def same_day_players(rows: list[dict]) -> int:
                return _distinct_player_count([prop for _, group in props_by_platform(entry_platform, rows) for prop in group])
            wider_board = same_day_players(live_props) > same_day_players(raw_props)
        else:
            wider_board = _distinct_player_count(live_props) > _distinct_player_count(raw_props)
        if line_mode != "standard" or selected_game_keys or wider_board:
            raw_props = live_props
            source = "live_provider_board"
    raw_props = align_offers(raw_props, picks, direction_filter)
    cache_key = (
        entry_platform, sport_filter or "ALL", int(leg_count), direction_filter, line_mode, min_leg_confidence, selected_stat, tuple(sorted(selected_game_keys)),
        tuple(sorted(avoid_prop_keys or set())), id(suggest),
        tuple(
            (str(prop.get("platform") or ""), str(prop.get("player") or ""), str(prop.get("stat") or ""),
             float(prop.get("line") or 0.0), str(prop.get("direction") or ""),
             str(prop.get("offer_snapshot_id") or ""), str(prop.get("_generator_pool_source") or ""),
             _generator_offer_id(prop), bool(prop.get("adjusted_odds")),
             tuple(prop.get("allowed_directions") or ()), prop.get("parlayapi_observed_at"),
             str(prop.get("recommendation_snapshot_id") or ""), prop.get("projection"), prop.get("confidence"))
            for prop in raw_props[:150]
        ),
    )
    cached = _ENTRY_GENERATOR_CACHE.get(cache_key)
    if cached is not None:
        payload = deepcopy(cached)
        payload["performance"] = {
            "cache_hit": True,
            "generation_ms": round((time.perf_counter() - started) * 1000.0, 1),
            "source": source,
        }
        return payload
    platform_pairs = props_by_platform(entry_platform, raw_props)
    if not platform_pairs and source == "daily_briefing_snapshot":
        raw_props = align_offers(
            live_props if live_props is not None else filter_offers(fetch_props(entry_platform, sport_filter)),
            picks, direction_filter,
        )
        if selected_game_keys:
            raw_props = [prop for prop in raw_props if _generator_game_key(prop) in selected_game_keys]
        platform_pairs = props_by_platform(entry_platform, raw_props)
        source = "live_provider_fallback"
    if not platform_pairs and selected_stat:
        return {
            "suggestions": [], "mode": "stat_unavailable", "available_players": 0,
            "qualifying_players": 0 if min_leg_confidence else None,
            "reviewed_qualifying_players": 0 if min_leg_confidence else None,
            "message": f"No same-day offers for {canonical_stat_label(stat)} match these filters. Try another stat or choose All stats.",
        }
    if sport_filter in {"NFL", "NCAAF"} and not platform_pairs:
        future = []
        for prop in raw_props:
            if str(prop.get("league") or prop.get("sport") or "").upper() != sport_filter:
                continue
            game_time = str(prop.get("game_time") or "").strip()
            if game_time and str(prop.get("season_type") or "").lower() != "season_long":
                future.append(game_time)
        next_slate = min(future, default="")
        return {
            "suggestions": [],
            "mode": "waiting_for_nfl_lines",
            "next_available_slate": next_slate,
            "message": (
                f"No same-day, full-game {'college football' if sport_filter == 'NCAAF' else 'NFL'} player props are posted on the selected platform. "
                + (f"The next provider-backed {sport_filter} slate begins {next_slate}. " if next_slate else "")
                + "EdgeIQ keeps future and season-long offers out of today's entry generator and waits for a confirmed matchup and kickoff."
            ),
        }
    if not platform_pairs:
        next_slate = min(
            (str(prop.get("game_time") or "").strip() for prop in raw_props if prop.get("game_time")),
            default="",
        )
        if entry_platform == "DraftKings Pick6":
            return {
                "suggestions": [],
                "mode": "draftkings_feed_unavailable",
                "platform": entry_platform,
                "leg_count": leg_count,
                "maximum_legs": maximum_legs,
                "message": (
                    "No usable DraftKings Pick6 snapshot is available. Add APIFY_TOKEN, then use Refresh Providers once. "
                    "EdgeIQ reuses that actor result for one hour to avoid unnecessary pay-per-event runs. "
                    "The current actor supports MLB, NBA, NHL, soccer, PGA, UFC, CS, LOL, VAL, COD, and NASCAR; it does not advertise NFL or WNBA."
                ),
                "performance": {
                    "cache_hit": False,
                    "generation_ms": round((time.perf_counter() - started) * 1000.0, 1),
                    "source": source,
                },
            }
        return {
            "suggestions": [],
            "mode": "provider_lines_unavailable" if entry_platform == "Underdog" and not raw_props else "waiting_for_same_day_lines",
            "platform": entry_platform,
            "leg_count": leg_count,
            "maximum_legs": maximum_legs,
            "next_available_slate": next_slate,
            "message": (
                (
                    "No fresh Underdog lines are available. The direct feed may be unavailable, and the configured fallback may need provider access. "
                    if entry_platform == "Underdog" and not raw_props
                    else f"No same-day {entry_platform} card is available for this filter. "
                )
                + (f"The next posted slate begins {next_slate}. " if next_slate else "")
                + "EdgeIQ does not mix tomorrow's props into today's entry. Refresh Providers for current lines."
            ),
            "performance": {
                "cache_hit": False,
                "generation_ms": round((time.perf_counter() - started) * 1000.0, 1),
                "source": source,
            },
        }
    qualifying_players: set[str] = set()
    suggestions = _generate_entry_suggestions(
        platform_pairs, sport, leg_count, suggest, avoid_prop_keys or set(), direction_filter, line_mode, min_leg_confidence, qualifying_players,
    )
    if not suggestions and source == "daily_briefing_snapshot":
        if live_props is None:
            live_props = filter_offers(fetch_props(entry_platform, sport_filter))
            if selected_game_keys:
                live_props = [prop for prop in live_props if _generator_game_key(prop) in selected_game_keys]
        live_props = align_offers(live_props, picks, direction_filter)
        live_pairs = props_by_platform(entry_platform, live_props)
        if _distinct_player_count(live_props) >= _distinct_player_count(raw_props) and live_pairs:
            raw_props = live_props
            platform_pairs = live_pairs
            source = "live_provider_fallback"
            qualifying_players.clear()
            suggestions = _generate_entry_suggestions(
                platform_pairs, sport, leg_count, suggest, avoid_prop_keys or set(), direction_filter, line_mode, min_leg_confidence, qualifying_players,
            )
    restored_board = any(prop.get("_generator_pool_source") == "saved_provider_board" for prop in raw_props)
    serialized = [serialize_suggestion(suggestion) for suggestion in suggestions]
    adjusted_price_ids = {
        _generator_offer_id(prop) for _, rows in platform_pairs for prop in rows
        if entry_platform == "PrizePicks" and line_mode == "standard" and prop.get("adjusted_odds")
    } - {""}
    for card in serialized:
        if any(leg.get("preferred_direction") and leg["preferred_direction"] != leg.get("direction")
               for leg in card.get("entry", {}).get("props", [])):
            release = card.get("release_status") or {}
            card["release_status"] = {**release, "ok": False, "blocks": [
                *release.get("blocks", []), "Requested side differs from EdgeIQ's preferred pick.",
            ]}
            if "pass" not in str(card.get("action")).lower():
                card["action"] = "Track on Paper"
        if any(_generator_offer_id(leg) in adjusted_price_ids for leg in card.get("entry", {}).get("props", [])):
            release = card.get("release_status") or {}
            card["release_status"] = {**release, "ok": False, "blocks": [
                *release.get("blocks", []), "The sportsbook adjusted the payout on a standard line; verify the exact payout.",
            ]}
            if "pass" not in str(card.get("action") or "").lower():
                card["action"] = "Track on Paper"
            card["kelly_scenario"] = {
                **(card.get("kelly_scenario") or {}),
                "stake": None, "hypothetical": True,
                "message": (card.get("kelly_scenario") or {}).get("message")
                or "This card needs the sportsbook's adjusted payout before Kelly can be estimated.",
            }
    if min_leg_confidence:
        serialized = [
            card for card in serialized
            if len(legs := card.get("entry", {}).get("props", [])) == leg_count
            and all(float(prop.get("confidence") or 0) >= min_leg_confidence for prop in legs)
        ]
    if restored_board:
        for suggestion in serialized:
            suggestion["release_status"] = {
                **(suggestion.get("release_status") or {}), "ok": False,
                "message": "Saved provider board. Refresh the sportsbook before paid review.",
            }
    # Preliminary ranking scores are not comparable to the reviewed EdgeIQ score.
    serialized.sort(key=_reviewed_score_order)
    for rank, card in enumerate(serialized, start=1):
        card["rank"] = rank
    seen_keys: set[str] = set()
    reused_count = 0
    for suggestion in serialized:
        keys = [_serialized_prop_key(prop) for prop in suggestion.get("entry", {}).get("props", [])]
        reused_count += sum(1 for key in keys if key in seen_keys)
        seen_keys.update(keys)
        suggestion["diversification"] = {
            "prop_keys": keys,
            "reused_from_recent_batch": sum(1 for key in keys if key in (avoid_prop_keys or set())),
        }
    available_players = _distinct_player_count([prop for _, props in platform_pairs for prop in props])
    payload = {
        "suggestions": serialized,
        "mode": f"{entry_platform.lower()}_{leg_count}_leg",
        "platform": entry_platform,
        "leg_count": leg_count,
        "direction_filter": direction_filter,
        "stat_filter": canonical_stat_label(stat) if selected_stat else "",
        "game_key": game_key,
        "game_keys": sorted(selected_game_keys),
        "maximum_legs": maximum_legs,
        "available_players": available_players,
        "qualifying_players": len(qualifying_players) if min_leg_confidence else None,
        "reviewed_qualifying_players": _distinct_player_count([
            prop for card in serialized if card.get("review_status") == "complete"
            for prop in card.get("entry", {}).get("props", [])
        ]) if min_leg_confidence else None,
        "restored_provider_board": restored_board,
        "diversification": {
            "enabled": True,
            "unique_props": len(seen_keys),
            "unique_players": _distinct_player_count(
                [prop for row in serialized for prop in row.get("entry", {}).get("props", [])],
            ),
            "reused_props": reused_count,
            "recent_props_avoided": len(avoid_prop_keys or set()),
            "message": (
                "Cards favor different props when comparably strong verified alternatives are available."
            ),
        },
        "performance": {
            "cache_hit": False,
            "generation_ms": round((time.perf_counter() - started) * 1000.0, 1),
            "source": source,
        },
        "message": (
            f"No complete card met the {min_leg_confidence:g}% minimum on every leg. Try fewer legs or more games."
            if not serialized and min_leg_confidence else
            "Not enough eligible offers for that line mix and card size. Try fewer legs or more games."
            if not serialized and line_mode != "standard" else
            f"Only {available_players} distinct players have same-day {entry_platform} props for this filter; a {leg_count}-leg card needs {leg_count}. Try fewer legs, more games, or another sport."
            if not serialized and available_players < leg_count else
            "Same-day lines were found, but no card cleared the current evidence, correlation, and diversification filters. Try fewer legs or a paper entry."
            if not serialized else ""
        ),
    }
    _ENTRY_GENERATOR_CACHE.set(cache_key, deepcopy(payload), ttl=_ENTRY_GENERATOR_TTL_SECONDS)
    return payload


def _reviewed_score_order(card: dict) -> tuple[int, float]:
    if card.get("review_status") != "complete":
        return (2, 0)
    try:
        score = float(card["score"]) if card.get("score") is not None else float("nan")
    except (TypeError, ValueError):
        return (1, 0)
    return (0, -score) if isfinite(score) else (1, 0)


def _distinct_player_count(props: list[dict]) -> int:
    return len({key for prop in props if (key := canonical_person_key(prop.get("player")))})


def _generate_entry_suggestions(
    platform_pairs: list[tuple],
    sport: str,
    leg_count: int,
    suggest: Callable[..., list],
    avoid_prop_keys: set[str],
    direction_filter: str = "Both",
    line_mode: str = "standard",
    min_leg_confidence: float = 0,
    qualifying_players: set[str] | None = None,
) -> list:
    suggestions = []
    for platform_model, props in platform_pairs:
        ranked_props = sorted(
            props,
            key=lambda prop: (
                float(prop.get("source_score") or 0.0),
                int(prop.get("trending_count") or 0),
            ),
            reverse=True,
        )
        limit = 80 if direction_filter != "Both" else 40
        first_per_player = []
        remaining = []
        seen_players: set[str] = set()
        for prop in ranked_props:
            player = canonical_person_key(prop.get("player"))
            if player and player not in seen_players:
                first_per_player.append(prop)
                seen_players.add(player)
            else:
                remaining.append(prop)
        bounded_props = (first_per_player + remaining)[:limit]
        options: dict = {"preferred_only": True}
        if direction_filter != "Both":
            options["direction_filter"] = direction_filter
        if line_mode != "standard":
            options["line_mode"] = line_mode
        if min_leg_confidence:
            options["min_leg_confidence"] = min_leg_confidence
            options["qualifying_players"] = qualifying_players
        if sport != "All Sports":
            options["candidate_pool_limit"] = min(40, max(15, 5 * leg_count, 32 if direction_filter != "Both" else 0))
        suggestions.extend(
            suggest(
                bounded_props,
                sport,
                platform_model,
                limit=5,
                leg_count=leg_count,
                apply_feedback=True,
                diversify=True,
                avoid_prop_keys=avoid_prop_keys,
                **options,
            )
        )
    return suggestions


def _briefing_generator_props(briefing: dict, platform: str, sport_filter: str | None) -> list[dict]:
    """Reuse the immutable briefing shortlist before rescanning a large provider board."""
    if not briefing or (briefing.get("cache") or {}).get("stale"):
        return []
    selected_platform = str(platform or "").strip().lower()
    rows: list[dict] = []
    for prop in briefing.get("top_opportunities") or []:
        prop_platform = str(prop.get("platform") or briefing.get("platform") or "").strip().lower()
        prop_sport = str(prop.get("sport") or prop.get("league") or "").strip().upper()
        if selected_platform != "both" and prop_platform != selected_platform:
            continue
        if sport_filter and prop_sport != sport_filter:
            continue
        rows.append({
            **prop,
            "league": prop_sport,
            "platform": prop.get("platform") or briefing.get("platform") or platform,
        })
    return rows


def _serialized_prop_key(prop: dict) -> str:
    player = canonical_person_key(prop.get("player"))
    stat = str(prop.get("stat") or "").strip().lower().replace(",", "")
    direction = str(prop.get("direction") or "Over").strip().lower()
    return f"{player}|{stat}|{direction}|{float(prop.get('line') or 0.0):.2f}"


def confirmed_entry_suggestions_payload(
    sport: str,
    platform: str,
    *,
    confirmed_props: Callable[[str, str | None, int], dict],
    entry_platform: Callable[[str], object],
    mixed_risk: Callable[[list[dict], str, object], list],
    serialize_suggestion: Callable[[object], dict],
) -> dict:
    payload = confirmed_props(platform, _sport_filter(sport), 80)
    suggestion_sport = sport if sport != "All Sports" else payload["sport"]
    suggestions = mixed_risk(payload["raw_props"], suggestion_sport, entry_platform(platform))
    return {
        "suggestions": [serialize_suggestion(suggestion) for suggestion in suggestions],
        "confirmed_count": payload["count"],
        "platform": platform,
        "sport": sport,
        "mode": "confirmed_props_top_5",
    }


def crazy_six_payload(
    sport: str,
    platform: str,
    *,
    selected_entry_platforms: Callable[[str], list[str]],
    fetch_platform_props: Callable[[str], list[dict]],
    feed_pool: Callable[[list[dict], str | None], list[dict]],
    analyze_prop: Callable[[dict], dict],
    confirm_prop: Callable[[dict, dict], dict | None],
    prop_pool: Callable[[list[dict]], list[dict]],
    entry_platform: Callable[[str], object],
    suggest: Callable[..., list],
    serialize_suggestion: Callable[[object], dict],
    canonical_platform: Callable[[str], str],
    end_to_end_eligibility: Callable[[dict], dict],
    parse_game_time: Callable[[object], object | None],
) -> dict:
    sport_filter = _sport_filter(sport)
    requested_platforms = selected_entry_platforms(platform)
    platform_names = list(dict.fromkeys(requested_platforms))
    candidates: list[dict] = []
    available_sports: set[str] = set()
    for platform_name in platform_names:
        raw_props = feed_pool(fetch_platform_props(platform_name), sport_filter)[:24]
        confirmed_rows: list[dict] = []
        for raw in raw_props:
            raw_sport = str(raw.get("league") or "").upper()
            if sport_filter and raw_sport != sport_filter:
                continue
            confirmed = confirm_prop(raw, analyze_prop(raw))
            if confirmed is None:
                continue
            confirmed_rows.append(confirmed["_raw"])
            if raw_sport:
                available_sports.add(raw_sport)
            if len(confirmed_rows) >= 20:
                break
        pool = prop_pool(confirmed_rows)
        if len(pool) < 6:
            continue
        suggestions = suggest(
            pool,
            sport_filter or "All Sports",
            entry_platform(platform_name),
            limit=1,
            leg_count=6,
            max_same_team=1,
            exclude_correlated=True,
            apply_feedback=False,
        )
        correlation_relaxed = False
        if not suggestions:
            suggestions = suggest(
                pool,
                sport_filter or "All Sports",
                entry_platform(platform_name),
                limit=1,
                leg_count=6,
                max_same_team=2,
                exclude_correlated=False,
                apply_feedback=False,
            )
            correlation_relaxed = bool(suggestions)
        if suggestions:
            serialized = serialize_suggestion(suggestions[0])
            serialized.update(
                {
                    "risk_tier": "Crazy 6-Leg",
                    "correlation_relaxed": correlation_relaxed,
                    "max_same_team": 2 if correlation_relaxed else 1,
                }
            )
            candidates.append(serialized)
    candidates.sort(
        key=lambda row: (
            float(row.get("score") or 0.0),
            float((row.get("trust") or {}).get("score") or 0.0),
        ),
        reverse=True,
    )
    suggestion = candidates[0] if candidates else None
    props = suggestion.get("entry", {}).get("props", []) if suggestion else []
    suggestion_platform = suggestion.get("entry", {}).get("platform", "") if suggestion else ""
    return {
        "suggestion": suggestion,
        "platform": suggestion.get("entry", {}).get("platform", platform) if suggestion else platform,
        "requested_sport": sport,
        "requested_platform": platform,
        "fallback_platform_used": bool(suggestion)
        and canonical_platform(suggestion_platform) not in {canonical_platform(name) for name in requested_platforms},
        "sports_available": sorted(available_sports),
        "sports_used": sorted({str(prop.get("sport") or "").upper() for prop in props if prop.get("sport")}),
        "verification": {
            "end_to_end_verified": bool(props) and all(end_to_end_eligibility(prop)["eligible"] for prop in props),
            "current_provider_lines": bool(props) and all(prop.get("line") is not None for prop in props),
            "confirmed_game_times": bool(props)
            and all(parse_game_time(prop.get("game_time", "")) is not None for prop in props),
            "settlement_provider": "ESPN official box score",
            "unique_players": len({canonical_person_key(prop.get("player")) for prop in props}) == 6,
        },
        "warning": "Crazy 6-leg entries are high variance. Verified inputs make the card auditable, not safe or guaranteed profitable.",
    }


def optimized_entries_payload(
    platform: str,
    sport: str,
    min_legs: int,
    max_legs: int,
    limit: int,
    min_confidence: float,
    min_edge: float,
    max_same_team: int,
    exclude_correlated: bool,
    apply_feedback: bool,
    batch: bool = False,
    *,
    optimize: Callable[..., list],
    value_rank: Callable[[list, str, int], list[dict]],
    obstacles: Callable[[list[dict]], list],
) -> dict:
    maximum_legs = _maximum_legs(platform)
    if min_legs < 2 or max_legs > maximum_legs or min_legs > max_legs:
        raise RecommendationRequestError(
            f"Use a {platform} leg range between 2 and {maximum_legs}."
        )
    candidate_limit = min(15, max(limit * 3, limit)) if batch else limit
    suggestions = optimize(
        platform,
        _sport_filter(sport),
        min_legs,
        max_legs,
        candidate_limit,
        min_confidence,
        min_edge,
        max_same_team,
        exclude_correlated,
        apply_feedback,
    )
    serialized = value_rank(suggestions, platform, candidate_limit)
    if batch:
        from web.application.portfolio_service import diversified_card_batch

        serialized = diversified_card_batch(serialized, limit)
    portfolio_ready = [
        suggestion for suggestion in serialized
        if not (suggestion.get("portfolio") or {}).get("conflicts")
    ]
    return {
        "suggestions": serialized,
        "paid_ready_count": sum(
            1 for suggestion in portfolio_ready
            if (suggestion.get("release_status") or {}).get("ok")
        ),
        "portfolio_ready_count": len(portfolio_ready),
        "best_value_pick": serialized[0] if serialized else None,
        "obstacles": obstacles(serialized),
        "batch": {
            "requested": limit,
            "produced": len(serialized),
            "candidates": len(suggestions),
            "message": (
                "No same-day provider cards are available for this sport and platform. Refresh provider lines or check the next slate."
                if batch and not suggestions else
                f"Built {len(serialized)} of {limit} cards without repeating a player. "
                "More same-day eligible props or looser filters are needed for five."
                if batch and len(serialized) < limit else
                f"Built {len(serialized)} cards with no player repeated across the batch."
                if batch else ""
            ),
        } if batch else None,
        "platform": platform,
        "sport": sport,
        "min_legs": min_legs,
        "max_legs": max_legs,
        "maximum_legs": maximum_legs,
        "filters": {
            "min_confidence": min_confidence,
            "min_edge": min_edge,
            "max_same_team": max_same_team,
            "exclude_correlated": exclude_correlated,
            "apply_feedback": apply_feedback,
        },
    }


def _sport_filter(sport: str) -> str | None:
    return None if sport == "All Sports" else sport.upper()


def _maximum_legs(platform: str) -> int:
    return maximum_entry_legs(platform)
