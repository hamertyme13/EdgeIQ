from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException

from web.application.personal_edge_service import personal_edge_payload
from web.schemas import BetPayload

router = APIRouter(tags=["portfolio"])


@dataclass(frozen=True)
class PortfolioDependencies:
    dashboard: Callable[[], dict]
    personal_profile: Callable[[], dict]
    bets: Callable[[int, int], dict]
    save_bet: Callable[[BetPayload], dict]
    intelligence: Callable[[], dict]
    refresh_market: Callable[[], dict]
    ledger: Callable[[int, int, int | None, str | None, str | None], dict] | None = None


_deps_store: list[PortfolioDependencies] = []


def configure_portfolio_router(dependencies: PortfolioDependencies) -> None:
    if _deps_store:
        _deps_store[0] = dependencies
    else:
        _deps_store.append(dependencies)


def get_deps() -> PortfolioDependencies:
    if not _deps_store:
        raise HTTPException(status_code=503, detail="Portfolio tracking is still starting. Please try again.")
    return _deps_store[0]


DepsPortfolio = Annotated[PortfolioDependencies, Depends(get_deps)]


@router.get("/api/dashboard")
def dashboard(deps: DepsPortfolio = None) -> dict:  # type: ignore[assignment]
    _deps = deps if isinstance(deps, PortfolioDependencies) else get_deps()
    return _deps.dashboard()


@router.get("/api/analytics/personal-profile")
def personal_profile(deps: DepsPortfolio = None) -> dict:  # type: ignore[assignment]
    _deps = deps if isinstance(deps, PortfolioDependencies) else get_deps()
    return _deps.personal_profile()


@router.get("/api/analytics/personal-edge")
def personal_edge(mode: str = "real") -> dict:
    if mode not in {"real", "paper"}:
        raise HTTPException(status_code=400, detail="Choose Paid or Paper entries.")
    return personal_edge_payload(mode)


@router.get("/api/bets")
def bets(limit: int = 100, entry_limit: int = 50, deps: DepsPortfolio = None) -> dict:  # type: ignore[assignment]
    _deps = deps if isinstance(deps, PortfolioDependencies) else get_deps()
    return _deps.bets(limit, entry_limit)


@router.get("/api/ledger/settled")
def settled_ledger(
    limit: int = 20, offset: int = 0, entry_id: int | None = None,
    mode: str | None = None, platform: str | None = None, deps: DepsPortfolio = None,  # type: ignore[assignment]
) -> dict:
    _deps = deps if isinstance(deps, PortfolioDependencies) else get_deps()
    if _deps.ledger is None:
        raise HTTPException(status_code=503, detail="The settled ledger is not ready.")
    if (not 1 <= limit <= 100 or not 0 <= offset <= 100000
            or (entry_id is not None and not 1 <= entry_id <= 2147483647)
            or mode not in {None, "real", "paper"} or (platform and len(platform) > 50)):
        raise HTTPException(status_code=400, detail="Check the entry ID, filters, and page size.")
    return _deps.ledger(limit, offset, entry_id, mode, platform)


@router.post("/api/bets")
def save_bet(payload: BetPayload, deps: DepsPortfolio = None) -> dict:  # type: ignore[assignment]
    _deps = deps if isinstance(deps, PortfolioDependencies) else get_deps()
    return _deps.save_bet(payload)


@router.get("/api/portfolio/intelligence")
def portfolio_intelligence(deps: DepsPortfolio = None) -> dict:  # type: ignore[assignment]
    _deps = deps if isinstance(deps, PortfolioDependencies) else get_deps()
    return _deps.intelligence()


@router.post("/api/portfolio/refresh-market-data")
def refresh_portfolio_market_data(deps: DepsPortfolio = None) -> dict:  # type: ignore[assignment]
    _deps = deps if isinstance(deps, PortfolioDependencies) else get_deps()
    return _deps.refresh_market()
