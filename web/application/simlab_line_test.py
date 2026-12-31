"""Read-only historical comparisons, independent of the recommendation pipeline."""

from collections import defaultdict
from datetime import UTC, date, datetime
from math import isfinite
from zoneinfo import ZoneInfo

from analytics.card_outcome_audit import VERIFIED_SOURCES
from services.offer_snapshot import parsed_utc, provider_event_key
from utils.entity_normalization import canonical_matchup_key, canonical_person_key
from utils.stat_normalization import canonical_stat_label
from web.application.discounted_offer_comparison import calibrated_line_forecast
from web.application.nba_points_intelligence import verified_nba_points_research_history


def _games(history: list[dict], start: datetime, nba_points: bool) -> list[dict]:
    cutoff = min(start, datetime.now(UTC)).astimezone(ZoneInfo("America/New_York")).date()
    if nba_points:
        history = verified_nba_points_research_history(history, start)
    grouped = defaultdict(set)
    for row in history:
        if str(row.get("source") or "").lower() not in VERIFIED_SOURCES or row.get("status") != "played":
            continue
        try:
            day = date.fromisoformat(str(row.get("game_date"))[:10])
            actual = float(row["actual"])
        except (TypeError, ValueError, KeyError):
            continue
        matchup = canonical_matchup_key(row.get("game"))
        if day < cutoff and "@" in matchup and isfinite(actual):
            grouped[day, matchup].add(actual)
    return [{"date": day.isoformat(), "game": matchup, "actual": next(iter(values))}
            for (day, matchup), values in sorted(grouped.items(), reverse=True) if len(values) == 1][:15]


def _result(line: float, direction: str, games: list[dict]) -> dict:
    pushes = sum(game["actual"] == line for game in games)
    hits = sum(game["actual"] > line if direction == "Over" else game["actual"] < line for game in games)
    decisions = len(games) - pushes
    return {"line": line, "hits": hits, "decisions": decisions, "pushes": pushes,
            "hit_rate": round(100 * hits / decisions, 1) if decisions else None}


def _forecast_details(snapshot: dict, calibration: dict | None) -> dict | None:
    if not calibration or snapshot.get("source") != "verified_history_distribution":
        return None
    if any(not isinstance(calibration.get(key), (float, int)) or not 0 <= calibration[key] <= 100
           for key in ("raw_probability", "probability")):
        return None
    return {
        "projection": snapshot.get("projection"), "spread": snapshot.get("standard_deviation"),
        "model_games": snapshot.get("sample_size"), "probability": calibration["probability"],
        "before_calibration": calibration["raw_probability"], "peers": calibration.get("sample_size", 0),
        "cap": calibration.get("confidence_cap"),
    }


def line_tests(props: list[dict], offers: list[dict], history: list[dict],
               calibration_rows: list[dict] | None = None) -> list[dict | None]:
    tests: list[dict | None] = []
    for prop in props:
        start = parsed_utc(prop.get("game_time"))
        direction = prop.get("direction")
        if not start or direction not in {"Over", "Under"} or prop.get("line_offer_type") != "standard" or any(
            prop.get(k) for k in ("adjusted_line", "is_premium_line", "is_discounted_line")
        ):
            tests.append(None)
            continue
        sport = prop.get("sport")
        stat = canonical_stat_label(prop.get("stat"))
        games = _games(history, start, sport == "NBA" and stat == "Points")
        line = float(prop["line"])
        alternate = []
        for offer in offers:
            if (offer.get("platform") != prop.get("platform") or
                    str(offer.get("line_offer_type") or offer.get("odds_type") or "").lower() not in {"goblin", "discounted"}
                    or offer.get("is_premium_line") or direction not in (offer.get("allowed_directions") or ["Over", "Under"])
                    or offer.get("direction") not in (None, "", direction)
                    or parsed_utc(offer.get("game_time")) != start
                    or canonical_person_key(offer.get("player")) != canonical_person_key(prop.get("player"))
                    or canonical_stat_label(offer.get("stat")) != stat
                    or str(offer.get("league") or offer.get("sport") or "").upper() != sport
                    or canonical_matchup_key(offer.get("game")) != canonical_matchup_key(prop.get("game"))
                    or not canonical_matchup_key(prop.get("game"))):
                continue
            event = provider_event_key(prop)
            if event and event != provider_event_key(offer):
                continue
            player_id = prop.get("provider_player_id")
            if player_id and str(player_id) != str(offer.get("provider_player_id") or offer.get("player_id") or ""):
                continue
            try:
                candidate = float(offer["line"])
            except (KeyError, TypeError, ValueError):
                continue
            if isfinite(candidate) and (candidate < line if direction == "Over" else candidate > line):
                alternate.append(candidate)
        snapshot = prop.get("forecast_snapshot") or {}
        standard = _result(line, direction, games)
        standard["forecast"] = _forecast_details(snapshot, snapshot.get("calibration"))
        discounts = []
        for threshold in sorted(set(alternate), reverse=direction == "Over"):
            discounted = _result(threshold, direction, games)
            discounted["forecast"] = _forecast_details(
                snapshot, calibrated_line_forecast(prop, discounted["line"], direction, calibration_rows or [])
                if standard["forecast"] else None,
            )
            discounts.append(discounted)
        tests.append({
            "player": prop["player"], "sport": sport, "stat": stat, "platform": prop["platform"],
            "game": prop.get("game"), "direction": direction, "games": games,
            "standard": standard, "discounted_lines": discounts,
        })
    return tests
