from __future__ import annotations

from collections.abc import Callable
from typing import Protocol

from analytics.ev import expected_value, sportsbook_probability
from analytics.hit_rate import estimate_hit_rate
from analytics.kelly import breakeven_probability, half_kelly, kelly_fraction, suggested_wager
from analytics.projection import auto_projection
from analytics.prop_metrics import calculate_confidence, calculate_directional_edge
from analytics.recommendation import recommendation as ev_recommendation
from utils.platforms import maximum_entry_legs
from web.schemas import AiEntryReviewPayload, EvPayload, ParlayChatPayload, ProjectionAssistPayload


class LocalModelPick(Protocol):
    suggestion: dict
    score: float
    reasons: list[str]
    cautions: list[str]


def parlay_chat_payload(
    payload: ParlayChatPayload,
    *,
    parse_request: Callable[[str, str], dict],
    find_suggestions: Callable[..., tuple[list, dict]],
    serialize_suggestion: Callable[[object], dict],
    local_response: Callable[[list[dict], dict], tuple[str, LocalModelPick | None]],
    ai_response: Callable[[str, list[dict], dict], tuple[str | None, str | None, str, str]],
    local_model_version: str,
    local_model_card: Callable[[list[dict]], dict],
    preview_3x: Callable[[list], list[dict]] | None = None,
) -> dict:
    request = parse_request(payload.message, payload.sport)
    if payload.try_balanced and request.get("risk_profile") == "safe":
        request["risk_profile"] = "balanced"
    if payload.leg_count is not None:
        request["leg_count"] = payload.leg_count
    request["game_keys"] = sorted({key.strip() for key in payload.game_keys if key.strip()})
    request["standard_only"] = payload.standard_only or request.get("standard_only", False)
    if payload.positive_ev_3x:
        request.update(positive_ev_3x=True, standard_only=True)
        if not request.get("sport"):
            request.update(sport="NBA", sport_label="NBA")
    request["locked_picks"] = list(dict.fromkeys(payload.locked_picks))
    request["replaced_picks"] = list(dict.fromkeys(payload.replaced_picks))
    revising = bool(request["locked_picks"] or request["replaced_picks"])
    if request.get("requires_game_selection") and not request["game_keys"]:
        return {"request": request, "suggestion": None, "alternatives": [],
                "message": "Load Today's Games and select the matchups you mean. No card was generated.",
                "ai_enabled": False, "model": local_model_version, "search": {"requires_game_selection": True}}
    requested_size = request["leg_count"]
    maximum = maximum_entry_legs(payload.platform)
    if payload.positive_ev_3x and (payload.platform, request["sport"], requested_size) != ("PrizePicks", "NBA", 2):
        return {"request": request, "suggestion": None, "alternatives": [],
                "message": "The 3× filter requires a two-pick NBA card on PrizePicks.",
                "ai_enabled": False, "model": local_model_version, "search": {"invalid_request": True}}
    if request.get("direction_conflict") or not 2 <= requested_size <= maximum:
        message = "Choose only Overs or only Unders, not both." if request.get("direction_conflict") else (
            f"{payload.platform} supports 2 to {maximum} legs. Choose a card size in that range."
        )
        return {"request": request, "suggestion": None, "alternatives": [], "message": message,
                "ai_enabled": False, "model": local_model_version, "search": {"invalid_request": True}}
    suggestions, search = find_suggestions(payload.platform, request)
    if payload.positive_ev_3x:
        if preview_3x is None:
            raise ValueError("Card preview unavailable")
        qualified = []
        for suggestion, result in zip(suggestions, preview_3x(suggestions), strict=True):
            if result["expected_value"] > 0 and result["all_hit_probability"] > 100 / 3:
                qualified.append((suggestion, result))
        qualified.sort(key=lambda pair: pair[1]["expected_value"], reverse=True)
        search.update(checked_cards=len(suggestions), positive_cards=len(qualified))
        serialized = [{**serialize_suggestion(item), "preview_3x": result} for item, result in qualified[:5]]
    else:
        serialized = [serialize_suggestion(suggestion) for suggestion in suggestions]
    # The assistant explains the highest EV card, but cannot reorder the shortlist.
    local_message, local_pick = local_response(serialized[:1] if payload.positive_ev_3x else serialized, request)
    selected = serialized[0] if serialized else None
    if local_pick and not payload.positive_ev_3x:
        selected = local_pick.suggestion
    ai_text, ai_error, ai_provider, ai_model = None, None, "", ""
    if selected:
        ai_text, ai_error, ai_provider, ai_model = ai_response(
            payload.message, [selected], request,
        )
    no_match = (
        "No card met these filters. "
        + ("Add a selected game or reduce the card size. " if request["game_keys"] else "Try fewer legs. ")
        + ("Standard lines only was kept. " if request["standard_only"] else "")
        + ("Only confirmed offers were considered." if request.get("confirmed_only") else "Refresh the selected provider for newer offers.")
    )
    if payload.positive_ev_3x:
        no_match = (f"No qualifying card at 3×. Checked {len(suggestions)} eligible pairs. "
                    "Both picks must hit more than one-third of the time to beat break-even.")
    elif revising:
        no_match = "No revision fit. A kept pick may no longer be available or may conflict with the filters. Your previous card was not changed."
    elif not selected and request.get("risk_profile") == "safe":
        search = {**search, "can_try_balanced": True}
        no_match = ("No card met the conservative filters. Try fewer legs, or search balanced cards "
                    "with the same sport, games, direction, line type and card size.")
    return {
        "message": ai_text or (local_message if selected else no_match),
        "suggestion": selected,
        "candidates": serialized,
        "alternatives": [candidate for candidate in serialized if candidate is not selected][:4 if payload.positive_ev_3x else 3],
        "ai_enabled": ai_text is not None,
        "model": ai_model if ai_text else local_model_version,
        "ai_provider": ai_provider if ai_text else "EdgeIQ Local",
        "local_model": {
            **local_model_card(serialized),
            "selected_score": local_pick.score if local_pick else 0.0,
            "reasons": local_pick.reasons if local_pick else [],
            "cautions": local_pick.cautions if local_pick else [],
        },
        "ai_error": ai_error,
        "request": request,
        "search": search,
    }


def ai_status_payload(
    api_key: str,
    *,
    ollama_status: Callable[[], dict],
    openai_model: Callable[[], str],
    openai_vision_model: Callable[[], str],
    local_model_version: str,
) -> dict:
    key = api_key.strip()
    ollama = ollama_status()
    return {
        "configured": bool(key) or bool(ollama.get("available")),
        "key_format_ok": key.startswith("sk-"),
        "active_provider": "Ollama" if ollama.get("available") else "OpenAI" if key.startswith("sk-") else "EdgeIQ Local",
        "model": openai_model(),
        "vision_model": openai_vision_model(),
        "ollama": ollama,
        "local_model": {
            "available": True,
            "model": local_model_version,
            "purpose": "Offline parlay ranking and recommendation fallback.",
        },
        "note": (
            f"Ollama is ready with {ollama.get('model')}."
            if ollama.get("available")
            else "OpenAI key is present and has the expected prefix."
            if key.startswith("sk-")
            else f"{ollama.get('note')} EdgeIQ Local remains available for recommendations."
        ),
    }


def entry_review_payload(
    payload: AiEntryReviewPayload,
    *,
    entry_from_payload: Callable[[AiEntryReviewPayload], object],
    analyze_entry: Callable[[object], dict],
    fallback_review: Callable[[dict], str],
    ai_review: Callable[[str, dict], tuple[str | None, str | None, str, str]],
    local_model_version: str,
) -> dict:
    analysis = analyze_entry(entry_from_payload(payload))
    fallback = fallback_review(analysis)
    ai_text, ai_error, ai_provider, ai_model = ai_review(payload.question, analysis)
    return {
        "review": ai_text or fallback,
        "analysis": analysis,
        "ai_enabled": ai_text is not None,
        "model": ai_model if ai_text else local_model_version,
        "ai_provider": ai_provider if ai_text else "EdgeIQ Local",
        "ai_error": ai_error,
    }


def trending_games_response(
    platform: str,
    sport: str,
    limit: int,
    *,
    fetch_props: Callable[[str, str | None], list[dict]],
    is_current_day: Callable[[dict], bool],
    top_props_by_sport: Callable[[list[dict], int, str | None], list[dict]],
    build_games: Callable[[list[dict], list[dict], int], list[dict]],
) -> dict:
    sport_filter = None if sport == "All Sports" else sport.upper()
    # A game browser should answer "what can I act on today", not become a
    # mixed-date provider archive. Rows without a scheduled game time are held
    # out because EdgeIQ cannot safely assign them to today's slate.
    props = [
        prop for prop in fetch_props(platform, sport_filter)
        if is_current_day(prop)
    ]
    props.sort(key=lambda prop: prop.get("trending_count", 0), reverse=True)
    ranked_props = top_props_by_sport(props, 5, sport_filter)
    games = build_games(props, ranked_props, limit)
    return {
        "games": games,
        "platform": platform,
        "sport": sport,
        "ranked_player_count": len({prop.get("player", "") for prop in ranked_props}),
        "game_day": "today",
    }


def game_context_response(
    game: str,
    sport: str,
    platform: str,
    *,
    build_context: Callable[[str, str | None, str], dict],
) -> dict:
    sport_filter = None if sport == "All Sports" else sport.upper()
    return build_context(game, sport_filter, platform)


def ev_analysis_payload(payload: EvPayload, *, bankroll: Callable[[], float]) -> dict:
    probability_decimal = payload.probability / 100
    sportsbook = sportsbook_probability(payload.odds) * 100
    ev_percent = expected_value(payload.odds, probability_decimal) * 100
    edge = payload.probability - sportsbook
    return {
        "sportsbook_probability": round(sportsbook, 2),
        "edge": round(edge, 2),
        "expected_value": round(ev_percent, 2),
        "break_even": round(breakeven_probability(payload.odds) * 100, 2),
        "full_kelly": round(kelly_fraction(payload.odds, probability_decimal) * 100, 2),
        "half_kelly": round(half_kelly(payload.odds, probability_decimal) * 100, 2),
        "suggested_wager": suggested_wager(payload.odds, probability_decimal, bankroll()),
        "recommendation": ev_recommendation(ev_percent),
    }


def projection_assist_payload(payload: ProjectionAssistPayload) -> dict:
    projection = payload.projection
    if projection is None:
        projection = auto_projection(payload.line, payload.trending_count)
    hit_rate = estimate_hit_rate(
        payload.player,
        payload.stat,
        payload.line,
        projection,
        payload.trending_count,
        payload.sport,
        direction=payload.direction,
    )
    edge = calculate_directional_edge(payload.line, projection, payload.direction)
    confidence = calculate_confidence(edge)
    grade = "A" if confidence >= 70 else "B" if confidence >= 60 else "C" if confidence >= 52 else "D"
    return {
        "player": payload.player,
        "sport": payload.sport,
        "stat": payload.stat,
        "line": payload.line,
        "projection": round(projection, 2),
        "edge": round(edge, 2),
        "confidence": round(confidence, 2),
        "estimated_hit_rate": hit_rate.estimated_hit_rate,
        "grade": grade,
        "source": hit_rate.source,
        "recommendation": "Consider" if confidence >= 60 and hit_rate.estimated_hit_rate >= 55 else "Watchlist",
        "reason": (
            f"Projection model sees {edge:+.2f} edge with {hit_rate.source} hit-rate context. "
            "Past betting history improves this once imported because calibration can learn where your confidence has been too high or too low."
        ),
    }
