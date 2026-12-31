"""Opt-in Underdog offer fallback from the Zen Studio Apify actor."""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import UTC, datetime
from pathlib import Path

import requests

from data.providers.apify_guard import actor_health, actor_runs_paused, detect_limit, plan_limited
from utils.stat_normalization import canonical_stat_label

ACTOR_URL = "https://api.apify.com/v2/acts/zen-studio~underdog-player-props/run-sync-get-dataset-items"
CACHE_PATH = Path(".edgeiq_cache/providers/underdog_apify.json")
CACHE_TTL_SECONDS = 3600
MAX_RUN_CHARGE_USD = 0.20
_LOCK = threading.Lock()
_LEAGUES = {"CFB": "NCAAF", "CS": "CS2", "LOL": "LOL", "VALORANT": "VALORANT"}
_ACTOR_LEAGUES = {
    "NBA": "NBA", "WNBA": "WNBA", "NFL": "NFL", "NCAAF": "CFB",
    "MLB": "MLB", "NHL": "NHL", "MMA": "MMA", "CS2": "CS",
    "VALORANT": "Valorant", "LOL": "LoL", "DOTA2": "Dota",
}


def configured() -> bool:
    return os.getenv("EDGEIQ_UNDERDOG_APIFY_ENABLED", "").strip() == "1" and bool(
        os.getenv("APIFY_TOKEN", "").strip() or os.getenv("APIFY_API_TOKEN", "").strip()
    )


def cache_status() -> dict:
    cached = _read_cache()
    limited = _plan_limit_active()
    return {
        **actor_health(CACHE_PATH),
        "configured": configured(),
        "cached": cached is not None,
        "age_seconds": cached[0] if cached else None,
        "row_count": len(cached[1]) if cached else 0,
        "fresh": bool(cached and cached[0] <= CACHE_TTL_SECONDS and not limited),
    }


def _plan_limit_active() -> bool:
    return plan_limited(CACHE_PATH)


def fetch_projections(sport: str | None = None) -> list[dict]:
    if not configured():
        return []
    requested = str(sport or "").upper()
    if requested and requested not in _ACTOR_LEAGUES:
        return []
    cache_path = CACHE_PATH.with_name(f"underdog_apify_{requested.lower()}.json") if requested else CACHE_PATH
    with _LOCK:
        if _plan_limit_active():
            return []
        cached = _read_cache(cache_path)
        if cached and cached[0] <= CACHE_TTL_SECONDS:
            return cached[1]
        if actor_runs_paused():
            return []
        token = (os.getenv("APIFY_TOKEN") or os.getenv("APIFY_API_TOKEN") or "").strip()
        leagues = (
            [_ACTOR_LEAGUES[requested]] if requested else
            [value.strip() for value in os.getenv("EDGEIQ_UNDERDOG_APIFY_LEAGUES", "MLB,NFL,WNBA").split(",") if value.strip()]
        )
        try:
            response = requests.post(
                ACTOR_URL, params={"timeout": 45, "maxTotalChargeUsd": MAX_RUN_CHARGE_USD},
                headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
                json={"leagues": leagues}, timeout=55,
            )
            response.raise_for_status()
            payload = response.json()
            items = payload if isinstance(payload, list) else payload.get("items", [])
            if detect_limit(CACHE_PATH, items):
                return []
            observed_at = datetime.now(UTC).isoformat()
            rows = [prop for item in items if (prop := normalize_offer(item, observed_at)) is not None]
            if rows or not cached or not cached[1]:
                _write_cache(rows, cache_path)
            return rows
        except (requests.RequestException, ValueError, TypeError):
            return cached[1] if cached and cached[0] <= CACHE_TTL_SECONDS else []


def normalize_offer(item: dict, observed_at: str) -> dict | None:
    if not isinstance(item, dict) or item.get("is_live") or item.get("status") != "active":
        return None
    if item.get("game_status") not in {"scheduled", "pre_game"}:
        return None
    if str(item.get("season_type") or "").lower() in {"season", "season_long"}:
        return None
    if str(item.get("line_type") or "").lower() not in {"balanced", "standard"}:
        return None
    player = str(item.get("player_name") or "").strip()
    stat = canonical_stat_label(str(item.get("stat") or "").replace("_", " "))
    league = str(item.get("league") or "").upper()
    league = _LEAGUES.get(league, league)
    home = str(item.get("home_team") or "").strip()
    away = str(item.get("away_team") or "").strip()
    offer_id = str(item.get("projection_id") or "").strip()
    start = str(item.get("game_start") or "").strip()
    try:
        line = float(item["line"])
        start_dt = datetime.fromisoformat(start.replace("Z", "+00:00"))
    except (KeyError, TypeError, ValueError):
        return None
    if (not all((player, stat, home, away, offer_id))
            or start_dt.tzinfo is None or start_dt <= datetime.now(UTC)):
        return None
    return {
        "projection_id": offer_id,
        "provider_offer_id": offer_id,
        "player_id": str(item.get("player_id") or ""),
        "player": player,
        "team": str(item.get("player_team") or ""),
        "position": str(item.get("player_position") or ""),
        "league": league,
        "stat": stat,
        "line": line,
        "standard_line": line,
        "line_offer_type": "standard",
        "game": f"{away} @ {home}",
        "game_time": start,
        "status": "pre_game",
        "platform": "Underdog",
        "provider_source": "Zen Studio Apify (third-party)",
        "offer_evidence_source": "Apify collector",
        "provider_offer_observed_at": observed_at,
        "provider_offer_verified_at": "",
        "payout_evidence": "unverified",
        "over_multiplier": item.get("higher_payout_multiplier"),
        "under_multiplier": item.get("lower_payout_multiplier"),
        "stale": False,
    }


def _read_cache(path: Path | None = None) -> tuple[int, list[dict]] | None:
    try:
        payload = json.loads((path or CACHE_PATH).read_text(encoding="utf-8"))
        age = max(0, int(time.time() - float(payload["saved_at"])))
        return age, [row for row in payload["rows"] if isinstance(row, dict)]
    except (OSError, KeyError, TypeError, ValueError):
        return None


def _write_cache(rows: list[dict], path: Path | None = None) -> None:
    path = path or CACHE_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps({"saved_at": time.time(), "rows": rows}), encoding="utf-8")
    temporary.replace(path)
