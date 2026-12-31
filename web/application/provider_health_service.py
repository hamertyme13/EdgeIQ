from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime

from data.providers import draftkings_pick6, pandascore, sleeper, sleeper_apify, statshawk, underdog_apify
from data.providers.cache import cache_metrics
from repository.repositories.settings_repository import SettingsRepository
from utils.time import utc_now
from web.application.provider_contracts import enrich_provider_health


def build_data_health_payload(
    provider_weights: dict[str, float],
    platform_memory: dict[str, dict[str, int]],
    settlement_status_key: str,
    endpoint_timings: dict | None = None,
    operational_health: dict | None = None,
) -> dict:
    providers = [
        provider_health_row("PrizePicks", "props", configured=True, key_env="", settlement_status_key=settlement_status_key),
        underdog_health_row(settlement_status_key),
        draftkings_pick6_health_row(settlement_status_key),
        sleeper_health_row(),
        provider_health_row(
            "OpenAI",
            "AI recommendations/screenshots",
            configured=bool(os.getenv("OPENAI_API_KEY")),
            key_env="OPENAI_API_KEY",
            settlement_status_key=settlement_status_key,
        ),
        provider_health_row(
            "SportsDataIO",
            "optional NFL/NBA/NHL final-stat cross-check",
            configured=bool(os.getenv("SPORTSDATAIO_API_KEY")),
            key_env="SPORTSDATAIO_API_KEY",
            settlement_status_key=settlement_status_key,
        ),
        provider_health_row(
            "NewsAPI",
            "news context",
            configured=bool(os.getenv("NEWSAPI_KEY")),
            key_env="NEWSAPI_KEY",
            settlement_status_key=settlement_status_key,
        ),
        provider_health_row(
            "OpenWeather",
            "outdoor weather",
            configured=bool(os.getenv("OPENWEATHER_API_KEY")),
            key_env="OPENWEATHER_API_KEY",
            settlement_status_key=settlement_status_key,
        ),
        provider_health_row(
            "The Odds API",
            "multi-book prices and no-vig market consensus",
            configured=bool(os.getenv("ODDS_API_KEY")),
            key_env="ODDS_API_KEY",
            settlement_status_key=settlement_status_key,
        ),
        provider_health_row(
            "Ball Don't Lie",
            "player stats",
            configured=bool(os.getenv("BALLDONTLIE_API_KEY") or os.getenv("BALLDONTLIE_PROPS_URL")),
            key_env="BALLDONTLIE_API_KEY",
            settlement_status_key=settlement_status_key,
        ),
        provider_health_row(
            "ESPN public",
            "final stats/injuries",
            configured=True,
            key_env="",
            settlement_status_key=settlement_status_key,
        ),
        provider_health_row(
            "NBA Stats",
            "Summer League final stats",
            configured=True,
            key_env="",
            settlement_status_key=settlement_status_key,
        ),
        pandascore_health_row(settlement_status_key),
        provider_health_row(
            "StatsHawk",
            "optional final box-score verification for supported team sports",
            configured=statshawk.configured(),
            key_env="STATSHAWK_API_KEY",
            settlement_status_key=settlement_status_key,
        ),
    ]
    providers = [enrich_provider_health(provider) for provider in providers]
    api_usage = dict(cache_metrics())
    memory_avoided = sum(
        metrics.get("memory_cache_hits", 0) + metrics.get("coalesced_hits", 0)
        for metrics in platform_memory.values()
    )
    api_usage["platform_memory"] = platform_memory
    api_usage["requests_avoided"] = int(api_usage.get("requests_avoided") or 0) + memory_avoided
    network_requests = int((api_usage.get("totals") or {}).get("network_requests") or 0)
    considered = int(api_usage["requests_avoided"]) + network_requests
    api_usage["avoidance_pct"] = (
        round(api_usage["requests_avoided"] / considered * 100.0, 1)
        if considered
        else 0.0
    )
    for provider in providers:
        provider["api_usage"] = provider_api_usage(provider["name"], api_usage)
    connected = sum(
        1
        for provider in providers
        if provider["status"] in {"connected", "fresh"} and provider.get("producing_data")
    )
    warnings = [
        provider
        for provider in providers
        if provider["status"] in {"missing_key", "not_configured", "configured", "empty", "stale", "degraded"}
    ]
    operational_health = operational_health or {}
    scheduler = operational_health.get("scheduler") or {}
    schedule = operational_health.get("schedule") or {}
    shadow = operational_health.get("shadow_evaluation") or {}
    settlement = operational_health.get("shadow_settlement") or {}
    nba_points_settlement = operational_health.get("nba_points_shadow_settlement") or {}
    nba_points_cohort = operational_health.get("nba_points_board_cohort") or {}
    nba_points_quotes = operational_health.get("nba_points_market_quotes") or {}
    research_memory = operational_health.get("research_memory") or {}
    complete_board = operational_health.get("complete_board") or {}
    plausibility_rejections = operational_health.get("plausibility_rejections") or []
    background_jobs = operational_health.get("background_jobs") or []
    deployment = operational_health.get("deployment") or {}
    operational_warnings = []
    if scheduler.get("failures"):
        operational_warnings.append("One or more scheduled jobs failed during the latest maintenance run.")
    overdue_jobs = schedule.get("overdue_jobs") or []
    if overdue_jobs:
        labels = ", ".join(str(job.get("name") or job.get("key") or "scheduled job") for job in overdue_jobs[:3])
        operational_warnings.append(f"Scheduled maintenance is overdue: {labels}.")
    if int(shadow.get("settlement_failures") or 0) > 0:
        operational_warnings.append("Some shadow predictions could not be matched to verified final stats after repeated attempts.")
    failed_jobs = [job for job in background_jobs if job.get("status") == "failed"]
    if failed_jobs:
        operational_warnings.append(
            f"{len(failed_jobs)} recent background job(s) failed. Review Background Work for the exact reason."
        )
    if shadow.get("queued") and not shadow.get("settled") and settlement.get("ran_at"):
        operational_warnings.append("Shadow settlement is running, but no verified outcomes have settled yet.")
    board_retry = complete_board.get("settlement_retry") or {}
    if int(board_retry.get("due") or 0) > 0:
        operational_warnings.append(str(board_retry.get("message") or "Provider-board results are ready to retry."))
    return {
        "providers": providers,
        "provider_weights": provider_weights,
        "api_usage": api_usage,
        "endpoint_performance": endpoint_timings or {
            "requests": 0,
            "slow_requests": 0,
            "slow_threshold_ms": 1000,
            "routes": [],
        },
        "operations": {
            "scheduler": scheduler,
            "schedule": schedule,
            "shadow_settlement": settlement,
            "nba_points_shadow_settlement": nba_points_settlement,
            "shadow_evaluation": shadow,
            "nba_points_board_cohort": nba_points_cohort,
            "nba_points_market_quotes": nba_points_quotes,
            "research_memory": research_memory,
            "complete_board": complete_board,
            "plausibility_rejections": plausibility_rejections,
            "background_jobs": background_jobs,
            "deployment": deployment,
            "warnings": operational_warnings,
            "status": "degraded" if operational_warnings else "healthy",
        },
        "summary": {
            "connected": connected,
            "total": len(providers),
            "warnings": len(warnings) + len(operational_warnings),
            "last_daily_refresh": SettingsRepository.get("last_daily_refresh", ""),
        },
    }


def provider_api_usage(name: str, usage: dict) -> dict:
    host_fragments = {
        "PrizePicks": ("prizepicks.com",),
        "Underdog": ("underdogfantasy.com",),
        "DraftKings Pick6": ("apify.com",),
        "Sleeper": ("sleeper.app",),
        "OpenAI": ("openai.com",),
        "SportsDataIO": ("sportsdata.io",),
        "StatsHawk": ("statshawk.ai",),
        "NewsAPI": ("newsapi.org",),
        "OpenWeather": ("openweathermap.org",),
        "The Odds API": ("the-odds-api.com",),
        "Ball Don't Lie": ("balldontlie.io",),
        "ESPN public": ("espn.com",),
        "NBA Stats": ("nba.com",),
    }
    fragments = host_fragments.get(name, ())
    totals: dict[str, int] = {}
    for host, metrics in (usage.get("hosts") or {}).items():
        if not any(fragment in host for fragment in fragments):
            continue
        for metric, value in metrics.items():
            totals[metric] = totals.get(metric, 0) + int(value)
    avoided = totals.get("cache_hits", 0) + totals.get("coalesced_hits", 0) + totals.get("not_modified", 0)
    memory = (usage.get("platform_memory") or {}).get(name, {})
    avoided += int(memory.get("memory_cache_hits") or 0) + int(memory.get("coalesced_hits") or 0)
    return {
        **totals,
        **{f"memory_{key}": value for key, value in memory.items()},
        "requests_avoided": avoided,
        "used_this_session": bool(totals or memory),
    }


def provider_health_row(
    name: str,
    purpose: str,
    configured: bool,
    key_env: str,
    settlement_status_key: str,
) -> dict:
    has_key = bool(os.getenv(key_env, "").strip()) if key_env else configured
    runtime = _safe_json_loads(SettingsRepository.get(provider_status_key(name), ""))
    if name == "ESPN public" and not runtime:
        settlement = _safe_json_loads(SettingsRepository.get(settlement_status_key, ""))
        if settlement:
            runtime = {
                "last_attempt_at": settlement.get("ran_at", ""),
                "last_success_at": settlement.get("ran_at", "") if settlement.get("ok") else "",
                "last_error_at": settlement.get("ran_at", "") if not settlement.get("ok") else "",
                "last_error": "" if settlement.get("ok") else settlement.get("message", "refresh failed"),
                "row_count": settlement.get("imported", 0),
            }
    last_success = str(runtime.get("last_success_at") or "")
    age = age_minutes(last_success)
    if runtime.get("last_error") and (
        not last_success or str(runtime.get("last_error_at") or "") >= last_success
    ):
        status = "degraded"
    elif last_success and age is not None:
        status = "empty" if int(runtime.get("row_count") or 0) <= 0 else "fresh" if age <= 30 else "stale"
    elif configured and has_key:
        status = "configured" if key_env else "available"
    elif configured and key_env and not has_key:
        status = "missing_key"
    else:
        status = "not_configured"
    return {
        "name": name,
        "purpose": purpose,
        "status": status,
        "configured": bool(configured),
        "key_env": key_env,
        "has_key": has_key,
        "last_success_at": last_success,
        "last_error": str(runtime.get("last_error") or ""),
        "age_minutes": age,
        "row_count": int(runtime.get("row_count") or 0),
        "producing_data": status == "fresh" and int(runtime.get("row_count") or 0) > 0,
        "verified_connection": bool(last_success),
        "message": provider_health_message(name, status, key_env, runtime),
    }


def draftkings_pick6_health_row(settlement_status_key: str) -> dict:
    status = draftkings_pick6.cache_status()
    row = provider_health_row(
        "DraftKings Pick6",
        "Pick6 player props through Apify",
        configured=bool(status["configured"]),
        key_env="APIFY_TOKEN",
        settlement_status_key=settlement_status_key,
    )
    row["actor_fallback"] = status
    if status["cached"]:
        row.update({
            "status": "fresh" if status["fresh"] else "stale",
            "age_minutes": int(status["age_seconds"] or 0) // 60,
            "row_count": int(status["row_count"] or 0),
            "producing_data": bool(status["fresh"] and int(status["row_count"] or 0) > 0),
            "verified_connection": True,
            "message": (
                f"DraftKings Pick6 has {status['row_count']} cached offers. "
                "Apify actor runs are limited and are reused for one hour."
            ),
        })
    return row


def underdog_health_row(settlement_status_key: str) -> dict:
    row = provider_health_row(
        "Underdog", "player props from direct or optional third-party feeds",
        configured=True, key_env="", settlement_status_key=settlement_status_key,
    )
    actor = underdog_apify.cache_status()
    row["actor_fallback"] = actor
    if actor["configured"] and actor["fresh"] and actor["row_count"]:
        row.update({
            "status": "fresh", "row_count": actor["row_count"],
            "age_minutes": actor["age_seconds"] // 60,
            "producing_data": True, "verified_connection": True,
            "message": (
                f"Underdog has {actor['row_count']} recent third-party actor offers. "
                "Confirm each line in Underdog before placing an entry."
            ),
        })
    elif actor.get("plan_limit_reached"):
        row["message"] = "The Underdog Apify actor reached its plan limit and returned no offers. Check the actor subscription before retrying."
    elif row["status"] == "available":
        row.update({
            "status": "configured",
            "message": (
                "Underdog has not completed a verified prop refresh. "
                "The optional Apify fallback is enabled."
                if actor["configured"] else
                "Underdog has not completed a verified prop refresh; the optional Apify fallback is off."
            ),
        })
    return row


def provider_health_message(
    name: str,
    status: str,
    key_env: str,
    runtime: dict | None = None,
) -> str:
    runtime = runtime or {}
    if status == "fresh":
        return f"{name} returned {int(runtime.get('row_count') or 0)} usable rows recently."
    if status == "empty":
        return f"{name} completed a refresh but returned no usable rows. Treat it as unavailable until data returns."
    if status == "stale":
        return f"{name} last succeeded at {runtime.get('last_success_at')}; refresh before relying on it."
    if status == "degraded":
        return f"{name} most recent refresh failed: {runtime.get('last_error') or 'provider unavailable'}."
    if status in {"connected", "available"}:
        return f"{name} is available to EdgeIQ."
    if status == "configured":
        return f"{name} is configured but has not completed a recent verified refresh."
    if status == "missing_key":
        return f"Set {key_env} to enable {name}."
    if name == "StatsHawk":
        return "Optional final-stat feed. Set STATSHAWK_API_KEY in the EdgeIQ runtime to enable it."
    return f"{name} is not configured yet."


def age_minutes(value: object) -> int | None:
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value or "").strip()
        if not text:
            return None
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    current = utc_now()
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    return max(0, int((current.astimezone(UTC) - parsed.astimezone(UTC)).total_seconds() / 60))


def provider_status_key(name: object) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", str(name or "").strip().lower()).strip("_") or "unknown"
    return f"provider_fetch_status:{slug}"


def pandascore_health_row(settlement_status_key: str) -> dict:
    row = provider_health_row(
        "PandaScore",
        "verified CS2, League of Legends, Dota 2, and Valorant final player stats",
        configured=pandascore.configured(),
        key_env="PANDASCORE_API_KEY",
        settlement_status_key=settlement_status_key,
    )
    if pandascore.key_configured() and not pandascore.configured():
        row.update({
            "status": "degraded",
            "configured": False,
            "has_key": True,
            "message": (
                "A PandaScore key is configured, but historical player-stat access is not confirmed. "
                "Verify that your plan includes historical player stats before enabling PANDASCORE_HISTORICAL_STATS_ENABLED."
            ),
        })
    return row


def sleeper_health_row() -> dict:
    status = sleeper.public_api_status()
    actor = sleeper_apify.cache_status()
    player_cache = status["player_cache"]
    cache_label = "fresh" if player_cache["fresh"] else "not warmed"
    if player_cache["cached"] and not player_cache["fresh"]:
        cache_label = "stale"
    row = {
        "name": "Sleeper",
        "purpose": "public NFL player metadata/trends; optional prop-feed import",
        "status": "available" if status["props_configured"] else "context_only",
        "configured": status["props_configured"],
        "key_env": "APIFY_TOKEN" if actor["configured"] else "",
        "has_key": actor["configured"],
        "auth_required": actor["configured"],
        "read_only": True,
        "props_configured": status["props_configured"],
        "player_cache": player_cache,
        "actor_fallback": actor,
        "message": (
            "Public read-only trends need no key; "
            f"player cache is {cache_label}. "
            f"{'Apify Pick em actor is enabled.' if actor['configured'] else 'Pick em prop feed configured.' if status['props_configured'] else 'Pick em lines are not connected; configure a feed or enable the Apify actor.'}"
        ),
    }
    if actor["configured"] and actor["fresh"] and actor["row_count"]:
        row.update({
            "status": "fresh", "row_count": actor["row_count"],
            "age_minutes": actor["age_seconds"] // 60,
            "producing_data": True, "verified_connection": True,
            "message": (
                f"Sleeper has {actor['row_count']} recent third-party actor offers. "
                "Confirm each line in Sleeper before placing an entry."
            ),
        })
    return row


def _safe_json_loads(value: str) -> dict:
    try:
        return json.loads(value) if value else {}
    except (TypeError, ValueError):
        return {}
