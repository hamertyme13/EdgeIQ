from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from services import odds as sportsbook_odds
from web.application.best_lines_service import best_lines_payload
from web.schemas import BoostAnalysisPayload, HedgeCalculatorPayload, MiddleCalculatorPayload

router = APIRouter(prefix="/api/market", tags=["market"])


@dataclass(frozen=True)
class MarketDependencies:
    line_shop: Callable[..., dict]
    cached_props: Callable[[str, str | None], list[dict]]
    capture_offers: Callable[[list[dict]], list[dict]]
    sharp_consensus: Callable[..., dict]
    hedge_calculator: Callable[[HedgeCalculatorPayload], dict]
    middle_calculator: Callable[[MiddleCalculatorPayload], dict]
    boost_analysis: Callable[[BoostAnalysisPayload], dict]
    ev_scanner: Callable[..., list[dict]]
    timing_alerts: Callable[..., list[dict]]
    clv_report: Callable[[], dict]
    offer_outcome: Callable[[str, str], dict] | None = None


_deps_store: list[MarketDependencies] = []


def configure_market_router(dependencies: MarketDependencies) -> None:
    if _deps_store:
        _deps_store[0] = dependencies
    else:
        _deps_store.append(dependencies)


def get_deps() -> MarketDependencies:
    if not _deps_store:
        raise HTTPException(status_code=503, detail="Market analysis is still starting. Please try again.")
    return _deps_store[0]


DepsMark = Annotated[MarketDependencies, Depends(get_deps)]


@router.get("/offer-outcome/{snapshot_id}")
def offer_outcome(snapshot_id: str, direction: str = "Over", deps: DepsMark = None) -> dict:  # type: ignore[assignment]
    _deps = deps if isinstance(deps, MarketDependencies) else get_deps()
    if len(snapshot_id) != 64 or any(character not in "0123456789abcdef" for character in snapshot_id.lower()):
        raise HTTPException(status_code=400, detail="Choose a valid saved offer ID.")
    if direction not in {"Over", "Under"}:
        raise HTTPException(status_code=400, detail="Choose Over or Under.")
    if _deps.offer_outcome is None:
        raise HTTPException(status_code=503, detail="Offer results are not ready yet.")
    return _deps.offer_outcome(snapshot_id, direction)


@router.get("/best-lines")
def best_lines(player: str, stat: str, sport: str, platform: str = "Both",
               direction: str = "Over", over_odds: int | None = None,
               under_odds: int | None = None, deps: DepsMark = None) -> dict:  # type: ignore[assignment]
    _deps = deps if isinstance(deps, MarketDependencies) else get_deps()
    if direction not in {"Over", "Under"}:
        raise HTTPException(status_code=400, detail="Choose Over or Under.")
    payload = _deps.line_shop(player, stat, None if sport == "All Sports" else sport.upper(), platform, over_odds, under_odds)
    result = best_lines_payload(payload, direction)
    result["lines"] = _deps.capture_offers(result["lines"])
    return {**result,
            "manual_no_vig": payload.get("no_vig") if payload.get("no_vig_source") == "Manual odds" else None}


@router.get("/best-lines/browse")
def browse_best_lines(sport: str, stat: str = "", platform: str = "Both",
                      direction: str = "Over", deps: DepsMark = None) -> dict:  # type: ignore[assignment]
    _deps = deps if isinstance(deps, MarketDependencies) else get_deps()
    if sport == "All Sports" or not sport.strip():
        raise HTTPException(status_code=400, detail="Choose one sport to browse offers.")
    if direction not in {"Over", "Under"}:
        raise HTTPException(status_code=400, detail="Choose Over or Under.")
    from datetime import UTC, datetime

    now = datetime.now(UTC)
    rows = []
    for prop in _deps.cached_props(platform, sport.upper()):
        if stat and str(prop.get("stat") or "").casefold() != stat.casefold():
            continue
        try:
            start = datetime.fromisoformat(str(prop.get("game_time") or "").replace("Z", "+00:00"))
            if start.tzinfo is None or start <= now:
                continue
            line_value = prop.get("line")
            if line_value is None:
                continue
            line = float(line_value)
            if not (-10000 < line < 10000):
                continue
        except (TypeError, ValueError):
            continue
        rows.append({**prop, "sport": prop.get("league") or prop.get("sport"), "line": line})
    rows.sort(key=lambda item: (-int(item.get("trending_count") or 0), str(item.get("game_time"))))
    result = best_lines_payload({"sport": sport.upper(), "stat": stat, "lines": rows[:50]}, direction)
    result["lines"] = _deps.capture_offers(result["lines"])
    result["total_matching"] = len(rows)
    result["limit"] = 50
    result["message"] = "Cached offers only; showing up to 50. Refresh providers for newer lines. Live availability and EV are unverified."
    return result


@router.get("/line-shop")
def line_shop(
    player: str,
    stat: str,
    sport: str = "All Sports",
    platform: str = "Both",
    over_odds: int | None = None,
    under_odds: int | None = None,
    deps: DepsMark = None,  # type: ignore[assignment]
) -> dict:
    _deps = deps if isinstance(deps, MarketDependencies) else get_deps()
    sport_filter = None if sport == "All Sports" else sport.upper()
    return _deps.line_shop(player, stat, sport_filter, platform, over_odds, under_odds)


@router.get("/sharp-consensus")
def sharp_consensus(
    player: str,
    stat: str,
    sport: str = "All Sports",
    platform: str = "Both",
    over_odds: int | None = None,
    under_odds: int | None = None,
    deps: DepsMark = None,  # type: ignore[assignment]
) -> dict:
    _deps = deps if isinstance(deps, MarketDependencies) else get_deps()
    sport_filter = None if sport == "All Sports" else sport.upper()
    return _deps.sharp_consensus(player, stat, sport_filter, platform, over_odds, under_odds)


@router.get("/player-odds")
def player_market_odds(
    player: str,
    stat: str,
    sport: str,
    game: str,
    line: float,
    direction: str = "Over",
    team: str = "",
) -> dict:
    return sportsbook_odds.get_player_prop_consensus(
        player,
        stat,
        sport,
        game,
        line,
        direction,
        team,
    )


@router.post("/hedge-calculator")
def hedge_calculator(payload: HedgeCalculatorPayload, deps: DepsMark = None) -> dict:  # type: ignore[assignment]
    _deps = deps if isinstance(deps, MarketDependencies) else get_deps()
    return _deps.hedge_calculator(payload)


@router.post("/middle-calculator")
def middle_calculator(payload: MiddleCalculatorPayload, deps: DepsMark = None) -> dict:  # type: ignore[assignment]
    _deps = deps if isinstance(deps, MarketDependencies) else get_deps()
    return _deps.middle_calculator(payload)


@router.post("/boost-analysis")
def boost_analysis(payload: BoostAnalysisPayload, deps: DepsMark = None) -> dict:  # type: ignore[assignment]
    _deps = deps if isinstance(deps, MarketDependencies) else get_deps()
    return _deps.boost_analysis(payload)


@router.get("/ev-scanner")
def ev_scanner(
    platform: str = "Both",
    sport: str = "All Sports",
    min_ev: float = 0.0,
    limit: int = 25,
    odds: int = -110,
    line_only: bool = False,
    deps: DepsMark = None,  # type: ignore[assignment]
) -> dict:
    if -100 < odds < 100:
        raise HTTPException(status_code=422, detail="Enter American odds of -100 or lower, or +100 or higher.")
    _deps = deps if isinstance(deps, MarketDependencies) else get_deps()
    sport_filter = None if sport == "All Sports" else sport.upper()
    rows = _deps.ev_scanner(platform, sport_filter, min_ev, limit, None if line_only else odds)
    return {
        "props": rows,
        "platform": platform,
        "sport": sport,
        "min_ev": min_ev,
        "odds": None if line_only else odds,
        "ev_basis": "line_comparison" if line_only else "assumed_american_odds",
        "ev_verified": False,
        "count": len(rows),
    }


@router.get("/timing-alerts")
def market_timing_alerts(
    platform: str = "PrizePicks",
    sport: str = "All Sports",
    limit: int = 8,
    odds: int = -110,
    min_confidence: float = 0.0,
    min_ev: float = -25.0,
    alert_type: str = "All",
    hide_outliers: bool = False,
    deps: DepsMark = None,  # type: ignore[assignment]
) -> dict:
    _deps = deps if isinstance(deps, MarketDependencies) else get_deps()
    sport_filter = None if sport == "All Sports" else sport.upper()
    rows = _deps.timing_alerts(
        platform,
        sport_filter,
        limit,
        odds,
        min_confidence,
        min_ev,
        alert_type,
        hide_outliers,
    )
    return {
        "alerts": rows,
        "platform": platform,
        "sport": sport,
        "count": len(rows),
    }


@router.get("/clv")
def clv_report(deps: DepsMark = None) -> dict:  # type: ignore[assignment]
    _deps = deps if isinstance(deps, MarketDependencies) else get_deps()
    return _deps.clv_report()
