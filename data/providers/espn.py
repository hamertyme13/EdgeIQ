"""ESPN public box-score provider for final player stats."""

from __future__ import annotations

import logging
from collections.abc import Iterable
from contextlib import suppress
from datetime import UTC, date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from data.providers.cache import get_json
from repository.repositories.final_stats_repository import FinalStatsRepository
from repository.repositories.plausibility_rejection_repository import PlausibilityRejectionRepository
from repository.repositories.research_evidence_repository import ResearchEvidenceRepository
from utils.entity_normalization import canonical_matchup_key, canonical_person_key, canonical_team_key
from utils.prop_plausibility import PlausibilityResult

_log = logging.getLogger(__name__)

_BASE = "https://site.api.espn.com/apis/site/v2/sports"
_SPORT_PATHS = {
    "WNBA": "basketball/wnba",
    "NBA": "basketball/nba",
    "NCAAM": "basketball/mens-college-basketball",
    "MLB": "baseball/mlb",
    "NFL": "football/nfl",
    "NCAAF": "football/college-football",
    "NHL": "hockey/nhl",
}
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/125.0.0.0 Safari/537.36",
    "Accept": "application/json",
}
_SLATE_TIME_ZONE = ZoneInfo("America/New_York")
_TEAM_ALIASES = {"GSV": "GS", "LAS": "LA", "LVA": "LA", "NYL": "NY", "PHO": "PHX"}


def refresh_final_stats_for_entries(entries: list[dict], lookback_days: int = 2) -> dict:
    """Fetch ESPN final box scores for the sports/dates represented by entries."""
    sports = sorted({
        str(prop.get("sport", "")).upper()
        for entry in entries
        for prop in entry.get("props", [])
        if str(prop.get("sport", "")).upper() in _SPORT_PATHS
    })
    rows: list[dict] = []
    errors: list[str] = []
    requested_dates: set[date] = set()
    for sport in sports:
        sport_entries = _entries_for_sport(entries, sport)
        sport_dates = _date_window(_entry_dates(sport_entries), lookback_days)
        requested_dates.update(sport_dates)
        for game_date in sport_dates:
            try:
                final_rows = fetch_final_stats(sport, game_date)
                rows.extend(final_rows)
                if sport != "NCAAM":
                    rows.extend(fetch_missing_entry_dnp_stats(sport_entries, sport, game_date, final_rows))
                rows.extend(fetch_unplayed_entry_stats(sport_entries, sport, game_date))
            except RuntimeError as exc:
                errors.append(f"{sport} {game_date.isoformat()}: {exc}")

    imported = FinalStatsRepository.upsert_many(rows) if rows else 0
    return {
        "provider": "espn",
        "sports": sports,
        "dates": [day.isoformat() for day in sorted(requested_dates)],
        "fetched_rows": len(rows),
        "imported": imported,
        "errors": errors,
    }


def refresh_live_stats_for_entries(entries: list[dict], lookback_days: int = 1) -> dict:
    """Fetch ESPN in-progress box score rows for pending entries."""
    sports = sorted({
        str(prop.get("sport", "")).upper()
        for entry in entries
        for prop in entry.get("props", [])
        if str(prop.get("sport", "")).upper() in _SPORT_PATHS
    })
    dates = _entry_dates(entries)

    rows: list[dict] = []
    errors: list[str] = []
    for sport in sports:
        for game_date in _date_window(dates, lookback_days):
            try:
                rows.extend(fetch_live_stats(sport, game_date))
            except RuntimeError as exc:
                errors.append(f"{sport} {game_date.isoformat()}: {exc}")

    imported = FinalStatsRepository.upsert_many(rows) if rows else 0
    return {
        "provider": "espn_live",
        "sports": sports,
        "dates": [day.isoformat() for day in _date_window(dates, lookback_days)],
        "fetched_rows": len(rows),
        "imported": imported,
        "errors": errors,
    }


def refresh_game_times_for_entries(entries: list[dict], lookback_days: int = 2) -> dict:
    """Fetch ESPN scoreboard start times for the sports/dates represented by entries."""
    sports = sorted({
        str(prop.get("sport", "")).upper()
        for entry in entries
        for prop in entry.get("props", [])
        if str(prop.get("sport", "")).upper() in _SPORT_PATHS
    })
    dates = _entry_dates(entries)

    rows: list[dict] = []
    errors: list[str] = []
    for sport in sports:
        for game_date in _date_window(dates, lookback_days):
            try:
                rows.extend(fetch_game_times(sport, game_date))
            except RuntimeError as exc:
                errors.append(f"{sport} {game_date.isoformat()}: {exc}")

    return {
        "provider": "espn",
        "sports": sports,
        "dates": [day.isoformat() for day in _date_window(dates, lookback_days)],
        "fetched_rows": len(rows),
        "rows": rows,
        "errors": errors,
    }


def fetch_game_times(sport: str, game_date: date) -> list[dict]:
    sport_key = sport.upper()
    path = _SPORT_PATHS.get(sport_key)
    if path is None:
        return []

    scoreboard = _scoreboard(path, game_date)
    rows: list[dict] = []
    for event in scoreboard.get("events", []):
        competition = _first(event.get("competitions", []))
        game_time = event.get("date") or competition.get("date")
        matchup = _event_matchup(event)
        if not matchup or not game_time:
            continue
        teams = {
            competitor.get("homeAway"): str((competitor.get("team") or {}).get("displayName") or "")
            for competitor in competition.get("competitors", [])
        }
        rows.append({
            "sport": sport_key,
            "game": matchup,
            "game_time": game_time,
            "game_date": game_date.isoformat(),
            "home_team": teams.get("home", ""),
            "away_team": teams.get("away", ""),
            "source": "espn",
            "provider_event_id": str(event.get("id") or ""),
        })
    return rows


def fetch_final_game_outcomes(sport: str, game_date: date, *, include_team_stats: bool = False) -> list[dict]:
    """Return official final team scores for settling versioned game predictions."""
    sport_key = sport.upper()
    path = _SPORT_PATHS.get(sport_key)
    if path is None:
        return []
    rows = []
    for event in _scoreboard(path, game_date).get("events", []):
        competition = _first(event.get("competitions", []))
        status = (competition.get("status", {}) if competition else {}).get("type", {})
        if not status.get("completed"):
            continue
        competitors = competition.get("competitors", []) if competition else []
        home = next((row for row in competitors if row.get("homeAway") == "home"), None)
        away = next((row for row in competitors if row.get("homeAway") == "away"), None)
        try:
            home_score = float((home or {})["score"])
            away_score = float((away or {})["score"])
        except (KeyError, TypeError, ValueError):
            continue
        rows.append({
            "game_id": str(event.get("id") or ""),
            "sport": sport_key,
            "game": _event_matchup(event),
            "game_date": game_date.isoformat(),
            "season_type": _event_season_type(event),
            "home_points": home_score,
            "away_points": away_score,
            "game_start": str(event.get("date") or competition.get("date") or ""),
            "home_team": str(((home or {}).get("team") or {}).get("displayName") or ""),
            "away_team": str(((away or {}).get("team") or {}).get("displayName") or ""),
            "home_aliases": [str(((home or {}).get("team") or {}).get(key) or "") for key in ("displayName", "shortDisplayName", "abbreviation")],
            "away_aliases": [str(((away or {}).get("team") or {}).get(key) or "") for key in ("displayName", "shortDisplayName", "abbreviation")],
            "source": "espn_official_scoreboard",
        })
        if include_team_stats and sport_key in {"NBA", "WNBA"}:
            summary = _summary(path, str(event.get("id") or ""), cache_variant="final")
            rows[-1]["pace"] = basketball_box_score_pace(summary, sport_key)
            rows[-1].update(basketball_team_shooting(summary))
    return rows


def basketball_team_shooting(summary: dict) -> dict:
    """Read official team shooting totals; omit a side whose box score is incomplete."""
    result = {}
    for team in (summary.get("boxscore") or {}).get("teams") or []:
        side = team.get("homeAway")
        if side not in {"home", "away"}:
            continue
        stats = {str(row.get("name") or ""): row.get("displayValue") for row in team.get("statistics") or []}
        try:
            made, attempts = (int(part) for part in str(stats["threePointFieldGoalsMade-threePointFieldGoalsAttempted"]).split("-", 1))
            paint = int(str(stats["pointsInPaint"]))
        except (KeyError, TypeError, ValueError):
            continue
        if not (0 <= made <= attempts <= 100 and 0 <= paint <= 200):
            continue
        result.update({
            f"{side}_three_pointers_made": made,
            f"{side}_three_pointers_attempted": attempts,
            f"{side}_points_in_paint": paint,
        })
    return result


def basketball_box_score_pace(summary: dict, sport: str) -> float | None:
    """Estimate possessions from complete team box scores, normalized for overtime."""
    from math import isfinite

    estimates = []
    for team in (summary.get("boxscore") or {}).get("teams") or []:
        stats = {str(row.get("name") or ""): row.get("displayValue") for row in team.get("statistics") or []}
        try:
            fga = float(str(stats["fieldGoalsMade-fieldGoalsAttempted"]).split("-")[1])
            fta = float(str(stats["freeThrowsMade-freeThrowsAttempted"]).split("-")[1])
            orb = float(stats["offensiveRebounds"])
            turnovers = float(stats["turnovers"])
        except (KeyError, ValueError, TypeError, IndexError):
            return None
        if not all(isfinite(value) and value >= 0 for value in (fga, fta, orb, turnovers)):
            return None
        estimates.append(fga + 0.44 * fta - orb + turnovers)
    competitions = (summary.get("header") or {}).get("competitions") or []
    period = int((competitions[0].get("status") or {}).get("period") or 4) if competitions else 4
    regulation = 48 if sport.upper() == "NBA" else 40
    elapsed = regulation + max(0, period - 4) * 5
    return round(sum(estimates) / 2 * regulation / elapsed, 2) if len(estimates) == 2 else None


def find_game_outcome(prop: dict) -> dict | None:
    """Return a binary official result for a tracked Game Winner leg."""
    sport_key = str(prop.get("sport") or "").upper()
    path = _SPORT_PATHS.get(sport_key)
    selected_team = str(prop.get("team") or prop.get("player") or "").strip()
    game = str(prop.get("game") or "").strip()
    if path is None or not selected_team or not game:
        return None
    game_time = str(prop.get("game_time") or "").strip()
    try:
        game_date = datetime.fromisoformat(game_time.replace("Z", "+00:00")).astimezone(_SLATE_TIME_ZONE).date()
    except (TypeError, ValueError):
        return None
    requested_game = canonical_matchup_key(game, _TEAM_ALIASES, sport=sport_key)
    selected_key = canonical_team_key(selected_team, _TEAM_ALIASES, sport=sport_key)
    scoreboard = _scoreboard(path, game_date, ttl_seconds=120)
    for event in scoreboard.get("events", []):
        competition = _first(event.get("competitions", []))
        status = (competition.get("status", {}) if competition else {}).get("type", {})
        if not status.get("completed") or canonical_matchup_key(
            _event_matchup(event), _TEAM_ALIASES, sport=sport_key,
        ) != requested_game:
            continue
        competitors = competition.get("competitors", []) if competition else []
        selected = next((row for row in competitors if selected_key in {
            canonical_team_key((row.get("team") or {}).get(label), _TEAM_ALIASES, sport=sport_key)
            for label in ("displayName", "shortDisplayName", "name", "abbreviation")
            if (row.get("team") or {}).get(label)
        }), None)
        if selected is None:
            selected_tokens = set(selected_key.split())
            selected = next((row for row in competitors if any(
                selected_tokens & set(canonical_person_key((row.get("team") or {}).get(label)).split())
                for label in ("displayName", "shortDisplayName", "name", "abbreviation")
                if (row.get("team") or {}).get(label)
            )), None)
        if selected is None:
            continue
        winner = bool(selected.get("winner"))
        return {
            "actual": 1.0 if winner else 0.0,
            "status": "played",
            "source": "espn_official_scoreboard",
            "game": _event_matchup(event),
            "game_date": game_date.isoformat(),
            "player": selected_team,
            "player_identity_id": None,
        }
    return None


def fetch_final_stats(
    sport: str, game_date: date, *, record_diagnostics: bool = True, only_event_id: str | None = None,
) -> list[dict]:
    sport_key = sport.upper()
    path = _SPORT_PATHS.get(sport_key)
    if path is None:
        return []

    scoreboard = _scoreboard(path, game_date)
    rows: list[dict] = []
    rejections: list[tuple[dict, PlausibilityResult, str]] = []
    position_facts: list[dict] = []
    for event in scoreboard.get("events", []):
        competition = _first(event.get("competitions", []))
        status = (competition.get("status", {}) if competition else {}).get("type", {})
        if not status.get("completed"):
            continue
        event_id = event.get("id")
        if not event_id or (only_event_id is not None and str(event_id) != only_event_id):
            continue
        summary = _summary(path, event_id, cache_variant="final")
        event_rows = _parse_summary(summary, sport_key, game_date, rejections=rejections)
        if sport_key == "NBA":
            _attach_nba_team_opportunity(summary, event_rows, (competition.get("status") or {}).get("period"))
        season_type = _event_season_type(event)
        if record_diagnostics and sport_key == "NBA" and season_type == "regular":
            appearances = nba_position_box_score(summary)
            if appearances:
                position_facts.append({
                    "sport": "NBA", "stat": "Points", "game": _matchup(summary),
                    "evidence_type": "nba_position_box_score", "source_name": "ESPN",
                    "source_url": f"https://www.espn.com/nba/boxscore/_/gameId/{event_id}",
                    "ttl_minutes": 525600,
                    "payload": {"game_id": str(event_id), "appearances": appearances},
                })
        for row in event_rows:
            row["season_type"] = season_type
            if sport_key in {"NBA", "NCAAM"}:
                row["provider_event_id"] = str(event_id)
                row["game_time"] = event.get("date") or competition.get("date") or ""
        rows.extend(event_rows)
    if record_diagnostics and rejections:
        try:
            PlausibilityRejectionRepository.record_many(rejections)
        except Exception:
            _log.exception("Could not save ESPN NBA participation diagnostics for %s", game_date)
    if position_facts:
        try:
            ResearchEvidenceRepository.record_many(position_facts)
        except Exception:
            _log.exception("Could not save ESPN NBA position evidence for %s", game_date)
    return rows


def nba_position_box_score(summary: dict) -> list[dict]:
    teams = (summary.get("boxscore") or {}).get("players") or []
    ids = [str((group.get("team") or {}).get("id") or "") for group in teams]
    if len(ids) != 2 or not all(ids) or ids[0] == ids[1]:
        return []
    rows = []
    for index, team in enumerate(teams):
        for group in team.get("statistics") or []:
            labels = [str(label).upper() for label in group.get("labels") or group.get("names") or []]
            if "MIN" not in labels or "PTS" not in labels:
                continue
            for row in group.get("athletes") or []:
                # Only the position on the box-score row is game-specific.
                position = row.get("position") or {}
                label = position.get("abbreviation") if isinstance(position, dict) else position
                position_group = {
                    "PG": "G", "SG": "G", "G": "G", "SF": "F", "PF": "F", "F": "F", "C": "C",
                }.get(str(label or "").upper())
                player_id = str((row.get("athlete") or {}).get("id") or "")
                if row.get("didNotPlay") or not player_id or not position_group:
                    continue
                values = row.get("stats") or []
                try:
                    minutes_text = str(values[labels.index("MIN")])
                    if ":" in minutes_text:
                        minutes_part, seconds_part = minutes_text.split(":", 1)
                        seconds = int(seconds_part)
                        if not 0 <= seconds < 60:
                            continue
                        minutes = int(minutes_part) + seconds / 60
                    else:
                        minutes = float(minutes_text)
                    points = float(values[labels.index("PTS")])
                except (IndexError, TypeError, ValueError):
                    continue
                if 0 < minutes <= 70 and 0 <= points <= 100 and points.is_integer():
                    rows.append({"player_id": player_id, "defense_team_id": ids[1 - index],
                                 "position_group": position_group, "points": points, "minutes": minutes})
    return sorted(rows, key=lambda row: (row["defense_team_id"], row["player_id"], row["position_group"], row["minutes"], row["points"]))


def _event_season_type(event: dict) -> str | None:
    season = event.get("season") or {}
    for candidate in (season.get("slug"), season.get("displayName"), season.get("name")):
        label = str(candidate or "").lower().replace("_", "-").replace(" ", "-")
        if "preseason" in label or "pre-season" in label:
            return "preseason"
        if "regular" in label:
            return "regular"
        if "postseason" in label or "playoff" in label:
            return "postseason"
    return None


def fetch_unplayed_entry_stats(entries: list[dict], sport: str, game_date: date) -> list[dict]:
    """Create DNP rows for entry legs whose entire event was postponed or canceled."""
    sport_key = sport.upper()
    path = _SPORT_PATHS.get(sport_key)
    if path is None:
        return []
    scoreboard = _scoreboard(path, game_date)
    rows: list[dict] = []
    for event in scoreboard.get("events", []):
        competition = _first(event.get("competitions", []))
        status = (competition.get("status", {}) if competition else {}).get("type", {})
        status_name = str(status.get("name") or status.get("description") or "").upper()
        if "POSTPON" not in status_name and "CANCEL" not in status_name:
            continue
        matchup = _event_matchup(event)
        for entry in entries:
            for prop in entry.get("props", []):
                if str(prop.get("sport") or "").upper() != sport_key:
                    continue
                if not _prop_matches_event(prop, matchup, game_date):
                    continue
                rows.append(_row(
                    str(prop.get("player") or ""),
                    str(prop.get("team") or ""),
                    sport_key,
                    str(prop.get("stat") or ""),
                    matchup,
                    game_date,
                    0.0,
                    "dnp",
                ))
    return rows


def fetch_missing_entry_dnp_stats(
    entries: list[dict],
    sport: str,
    game_date: date,
    final_rows: list[dict],
) -> list[dict]:
    """Mark a tracked player DNP only after their exact game has a final box score."""
    games = {str(row.get("game") or "") for row in final_rows if row.get("game")}
    players_by_game = {
        game: {
            canonical_person_key(row.get("player"))
            for row in final_rows
            if row.get("game") == game and row.get("player")
        }
        for game in games
    }
    rows: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for entry in entries:
        for prop in entry.get("props", []):
            if str(prop.get("sport") or "").upper() != sport.upper():
                continue
            matching_game = next((game for game in games if _prop_matches_event(prop, game, game_date)), "")
            if not matching_game:
                continue
            player_key = canonical_person_key(prop.get("player"))
            if not player_key or player_key in players_by_game.get(matching_game, set()):
                continue
            stat = str(prop.get("stat") or "").strip()
            key = (player_key, stat.lower(), matching_game)
            if not stat or key in seen:
                continue
            seen.add(key)
            rows.append(_row(
                str(prop.get("player") or ""),
                str(prop.get("team") or ""),
                sport.upper(),
                stat,
                matching_game,
                game_date,
                0.0,
                "dnp",
            ))
    return rows


def _prop_matches_event(prop: dict, matchup: str, game_date: date) -> bool:
    sport = prop.get("sport")
    matchup_key = canonical_matchup_key(matchup, _TEAM_ALIASES, sport=sport)
    requested_game = str(prop.get("game") or "")
    requested_key = canonical_matchup_key(requested_game, _TEAM_ALIASES, sport=sport)
    team_key = canonical_team_key(prop.get("team"), _TEAM_ALIASES, sport=sport)
    event_teams = matchup_key.split("@")
    game_matches = requested_key == matchup_key if "@" in requested_key else requested_key in event_teams
    if not team_key or not requested_key or team_key not in event_teams or not game_matches:
        return False
    game_time = str(prop.get("game_time") or "").strip()
    if not game_time:
        return True
    try:
        prop_date = datetime.fromisoformat(game_time.replace("Z", "+00:00")).date()
    except ValueError:
        return True
    return abs((prop_date - game_date).days) <= 1


def fetch_live_stats(sport: str, game_date: date) -> list[dict]:
    sport_key = sport.upper()
    path = _SPORT_PATHS.get(sport_key)
    if path is None:
        return []

    scoreboard = _scoreboard(path, game_date, ttl_seconds=45)
    rows: list[dict] = []
    for event in scoreboard.get("events", []):
        competition = _first(event.get("competitions", []))
        status = (competition.get("status", {}) if competition else {}).get("type", {})
        if status.get("completed"):
            continue
        state = str(status.get("state") or "").lower()
        if state not in {"in", "in_progress", "live"}:
            continue
        event_id = event.get("id")
        if not event_id:
            continue
        summary = _summary(path, event_id, ttl_seconds=30)
        rows.extend(_parse_summary(summary, sport_key, game_date, row_status="live"))
    return rows


def _scoreboard(path: str, game_date: date, ttl_seconds: int = 900) -> dict:
    dates = game_date.strftime("%Y%m%d")
    url = f"{_BASE}/{path}/scoreboard?dates={dates}"
    if path == _SPORT_PATHS["NCAAM"]:
        url += "&groups=50&limit=300"
    response = get_json(
        url,
        headers=_HEADERS,
        timeout=12,
        ttl_seconds=ttl_seconds,
        browser_fallback=True,
    )
    if getattr(response, "stale", False):
        raise RuntimeError("Official scoreboard refresh failed; the saved schedule is stale and cannot settle entries.")
    return response.data


def _summary(
    path: str,
    event_id: str,
    ttl_seconds: int = 86400,
    cache_variant: str = "",
) -> dict:
    url = f"{_BASE}/{path}/summary?event={event_id}"
    cache_key = f"{url}#{cache_variant}" if cache_variant else None
    return get_json(
        url,
        cache_key=cache_key,
        headers=_HEADERS,
        timeout=12,
        ttl_seconds=ttl_seconds,
        browser_fallback=True,
    ).data


def _parse_summary(
    summary: dict, sport: str, game_date: date, row_status: str = "played",
    *, rejections: list[tuple[dict, PlausibilityResult, str]] | None = None,
) -> list[dict]:
    if sport in {"WNBA", "NBA", "NCAAM"}:
        return _parse_basketball_summary(summary, sport, game_date, row_status=row_status, rejections=rejections)
    if sport == "MLB":
        return _parse_baseball_summary(summary, game_date, row_status=row_status)
    if sport in {"NFL", "NCAAF"}:
        return _parse_football_summary(summary, game_date, sport=sport, row_status=row_status)
    if sport == "NHL":
        return _parse_hockey_summary(summary, game_date, row_status=row_status)
    return []


def _parse_hockey_summary(summary: dict, game_date: date, row_status: str = "played") -> list[dict]:
    matchup = _matchup(summary)
    rows: list[dict] = []
    for team_group in summary.get("boxscore", {}).get("players", []):
        team = str(team_group.get("team", {}).get("abbreviation") or "")
        for group in team_group.get("statistics", []):
            category = str(group.get("name") or "").lower()
            labels = group.get("names") or group.get("labels") or []
            for athlete_row in group.get("athletes", []):
                athlete = athlete_row.get("athlete") or {}
                player = str(athlete.get("displayName") or "").strip()
                if not player:
                    continue
                if athlete_row.get("didNotPlay"):
                    player_rows = _hockey_dnp_rows(player, team, matchup, game_date)
                else:
                    stats = _stats_by_label(labels, athlete_row.get("stats", []))
                    # ESPN NHL labels SOG as shootoutGoals, not shots on goal.
                    keys = group.get("keys") or []
                    if "shootoutGoals" in keys:
                        stats.pop("SOG", None)
                    if "shotsTotal" in keys:
                        index = keys.index("shotsTotal")
                        values = athlete_row.get("stats") or []
                        if index < len(values) and str(values[index]).strip().isdigit():
                            stats["S"] = float(values[index])
                        else:
                            stats.pop("S", None)
                    player_rows = _hockey_stat_rows(
                        player, team, matchup, game_date, category, stats, row_status
                    )
                rows.extend(_with_athlete_identity(player_rows, athlete))
    return rows


def _hockey_stat_rows(
    player: str,
    team: str,
    game: str,
    game_date: date,
    category: str,
    stats: dict[str, float],
    status: str,
) -> list[dict]:
    if category == "goalies":
        values = {
            "Saves": stats.get("SV", 0.0),
            "Goalie Saves": stats.get("SV", 0.0),
            "Goals Against": stats.get("GA", 0.0),
            "Shots Against": stats.get("SA", 0.0),
        }
    else:
        goals = stats.get("G", 0.0)
        assists = stats.get("A", 0.0)
        values = {
            "Goals": goals,
            "Assists": assists,
            "Points": goals + assists,
            "Blocked Shots": stats.get("BS", 0.0),
            "Hits": stats.get("HT", 0.0),
        }
        if "S" in stats or "SOG" in stats:
            values["Shots on Goal"] = stats["S"] if "S" in stats else stats["SOG"]
    return [_row(player, team, "NHL", stat, game, game_date, actual, status) for stat, actual in values.items()]


def _hockey_dnp_rows(player: str, team: str, game: str, game_date: date) -> list[dict]:
    stats = (
        "Goals", "Assists", "Points", "Shots on Goal", "Blocked Shots", "Hits",
        "Saves", "Goalie Saves", "Goals Against", "Shots Against",
    )
    return [_row(player, team, "NHL", stat, game, game_date, 0.0, "dnp") for stat in stats]


def _parse_football_summary(
    summary: dict,
    game_date: date,
    sport: str = "NFL",
    row_status: str = "played",
) -> list[dict]:
    matchup = _matchup(summary)
    players: dict[tuple[str, str], dict] = {}
    for team_group in summary.get("boxscore", {}).get("players", []):
        team_abbr = team_group.get("team", {}).get("abbreviation", "")
        for stat_group in team_group.get("statistics", []):
            category = str(stat_group.get("name") or stat_group.get("displayName") or "").lower()
            labels = stat_group.get("names") or stat_group.get("labels") or []
            for athlete_row in stat_group.get("athletes", []):
                athlete = athlete_row.get("athlete", {})
                player = str(athlete.get("displayName") or "").strip()
                if not player:
                    continue
                provider_id = str(athlete.get("id") or athlete.get("uid") or "").strip()
                key = (provider_id or canonical_person_key(player), team_abbr)
                record = players.setdefault(key, {
                    "player": player,
                    "team": team_abbr,
                    "athlete": athlete,
                    "did_not_play": False,
                    "categories": {},
                })
                record["did_not_play"] = bool(record["did_not_play"] or athlete_row.get("didNotPlay"))
                if not athlete_row.get("didNotPlay"):
                    record["categories"][category] = {
                        "stats": _stats_by_label(labels, athlete_row.get("stats", [])),
                        "raw": {str(label).upper(): value for label, value in zip(labels, athlete_row.get("stats", []), strict=False)},
                    }

    rows: list[dict] = []
    for record in players.values():
        player = record["player"]
        team = record["team"]
        if record["did_not_play"] and not record["categories"]:
            player_rows = _football_dnp_rows(player, team, matchup, game_date, sport=sport)
        else:
            player_rows = _football_stat_rows(
                player,
                team,
                matchup,
                game_date,
                record["categories"],
                row_status,
                sport=sport,
            )
        rows.extend(_with_athlete_identity(player_rows, record["athlete"]))
    return rows


def _football_stat_rows(
    player: str,
    team: str,
    game: str,
    game_date: date,
    categories: dict[str, dict],
    status: str,
    sport: str = "NFL",
) -> list[dict]:
    passing = (categories.get("passing") or {}).get("stats", {})
    passing_raw = (categories.get("passing") or {}).get("raw", {})
    rushing = (categories.get("rushing") or {}).get("stats", {})
    receiving = (categories.get("receiving") or {}).get("stats", {})
    defensive = (categories.get("defensive") or {}).get("stats", {})
    interceptions = (categories.get("interceptions") or {}).get("stats", {})
    kicking = (categories.get("kicking") or {}).get("stats", {})
    kicking_raw = (categories.get("kicking") or {}).get("raw", {})

    values: dict[str, float] = {}
    if passing:
        completions, attempts = _made_attempted(passing_raw.get("C/ATT", "0/0"))
        values.update({
            "Pass Yards": passing.get("YDS", 0.0),
            "Passing Yards": passing.get("YDS", 0.0),
            "Pass TDs": passing.get("TD", 0.0),
            "Passing TDs": passing.get("TD", 0.0),
            "INT": passing.get("INT", 0.0),
            "INTs Thrown": passing.get("INT", 0.0),
            "Interceptions": passing.get("INT", 0.0),
            "Interceptions Thrown": passing.get("INT", 0.0),
            "Completions": completions,
            "Pass Completions": completions,
            "Passing Attempts": attempts,
            "Pass Attempts": attempts,
        })
    if rushing:
        values.update({
            "Rush Yards": rushing.get("YDS", 0.0),
            "Rushing Yards": rushing.get("YDS", 0.0),
            "Rush Attempts": rushing.get("CAR", 0.0),
            "Carries": rushing.get("CAR", 0.0),
            "Rush TDs": rushing.get("TD", 0.0),
            "Rushing TDs": rushing.get("TD", 0.0),
        })
    if receiving:
        values.update({
            "Rec Yards": receiving.get("YDS", 0.0),
            "Receiving Yards": receiving.get("YDS", 0.0),
            "Receptions": receiving.get("REC", 0.0),
            "Targets": receiving.get("TGTS", 0.0),
            "Rec TDs": receiving.get("TD", 0.0),
            "Receiving TDs": receiving.get("TD", 0.0),
        })
    if rushing or receiving:
        rush_yards = rushing.get("YDS", 0.0)
        rec_yards = receiving.get("YDS", 0.0)
        rush_tds = rushing.get("TD", 0.0)
        rec_tds = receiving.get("TD", 0.0)
        values.update({
            "Rush + Rec Yards": rush_yards + rec_yards,
            "Rush+Rec Yards": rush_yards + rec_yards,
            "Rush + Rec TDs": rush_tds + rec_tds,
            "Rush+Rec TDs": rush_tds + rec_tds,
        })
    if passing or rushing:
        pass_yards = passing.get("YDS", 0.0)
        rush_yards = rushing.get("YDS", 0.0)
        pass_tds = passing.get("TD", 0.0)
        rush_tds = rushing.get("TD", 0.0)
        values.update({
            "Pass + Rush Yards": pass_yards + rush_yards,
            "Pass+Rush Yards": pass_yards + rush_yards,
            "Pass + Rush TDs": pass_tds + rush_tds,
            "Pass+Rush TDs": pass_tds + rush_tds,
        })
    if defensive:
        total_tackles = defensive.get("TOT", 0.0)
        values.update({
            "Sacks": defensive.get("SACKS", 0.0),
            "Tackles": total_tackles,
            "Tackles + Assists": total_tackles,
            "Solo Tackles": defensive.get("SOLO", 0.0),
            "Assisted Tackles": defensive.get("AST", 0.0),
        })
    if interceptions:
        values.update({
            "Defensive Interceptions": interceptions.get("INT", 0.0),
            "Interceptions": interceptions.get("INT", 0.0),
        })
    if kicking:
        xp_made, xp_attempted = _made_attempted(kicking_raw.get("XP", "0/0"))
        fg_made, fg_attempted = _made_attempted(kicking_raw.get("FG", "0/0"))
        values.update({
            "XP Made": xp_made,
            "Extra Points Made": xp_made,
            "Extra Points Attempted": xp_attempted,
            "Field Goals Made": fg_made,
            "Field Goals Attempted": fg_attempted,
            "Kicking Field Goals Made": fg_made,
            "Kicking Field Goals Attempted": fg_attempted,
            "Longest Field Goal": kicking.get("LONG", 0.0),
            "Kicking Points": kicking.get("PTS", 0.0),
        })

    return [_row(player, team, sport, stat, game, game_date, actual, status) for stat, actual in values.items()]


def _football_dnp_rows(
    player: str,
    team: str,
    game: str,
    game_date: date,
    sport: str = "NFL",
) -> list[dict]:
    stats = [
        "Pass Yards", "Passing Yards", "Pass TDs", "Passing TDs", "INT", "INTs Thrown",
        "Interceptions", "Completions", "Pass Completions", "Passing Attempts", "Pass Attempts",
        "Rush Yards", "Rushing Yards", "Rush Attempts", "Carries", "Rush TDs", "Rushing TDs",
        "Rec Yards", "Receiving Yards", "Receptions", "Targets", "Rec TDs", "Receiving TDs",
        "Rush + Rec Yards", "Rush+Rec Yards", "Rush + Rec TDs", "Rush+Rec TDs", "Sacks",
        "Pass + Rush Yards", "Pass+Rush Yards", "Pass + Rush TDs", "Pass+Rush TDs",
        "Tackles", "Tackles + Assists", "Solo Tackles", "Assisted Tackles",
        "Defensive Interceptions",
        "XP Made", "Extra Points Made", "Extra Points Attempted", "Field Goals Made",
        "Field Goals Attempted", "Kicking Field Goals Made",
        "Kicking Field Goals Attempted", "Longest Field Goal", "Kicking Points",
    ]
    return [_row(player, team, sport, stat, game, game_date, 0.0, "dnp") for stat in stats]


def _made_attempted(value: Any) -> tuple[float, float]:
    text = str(value or "0/0").strip().replace("-", "/")
    parts = text.split("/", 1)
    if len(parts) != 2:
        return _numeric(text), 0.0
    return _numeric(parts[0]), _numeric(parts[1])


def _parse_baseball_summary(summary: dict, game_date: date, row_status: str = "played") -> list[dict]:
    rows: list[dict] = []
    matchup = _matchup(summary)
    for team_group in summary.get("boxscore", {}).get("players", []):
        team_abbr = team_group.get("team", {}).get("abbreviation", "")
        for stat_group in team_group.get("statistics", []):
            labels = stat_group.get("names") or stat_group.get("labels") or []
            label_keys = {str(label).upper() for label in labels}
            is_pitching = {"IP", "ER", "K"}.issubset(label_keys)
            for athlete_row in stat_group.get("athletes", []):
                athlete = athlete_row.get("athlete", {})
                player = athlete.get("displayName", "")
                if not player or athlete_row.get("didNotPlay"):
                    continue
                stats = _stats_by_label(labels, athlete_row.get("stats", []))
                if is_pitching:
                    rows.extend(_with_athlete_identity(_baseball_pitching_rows(
                        player,
                        team_abbr,
                        matchup,
                        game_date,
                        stats,
                        athlete_row,
                        row_status,
                    ), athlete))
                else:
                    rows.extend(_with_athlete_identity(_baseball_hitting_rows(
                        player,
                        team_abbr,
                        matchup,
                        game_date,
                        stats,
                        row_status,
                    ), athlete))
    return rows


def _baseball_hitting_rows(
    player: str,
    team: str,
    game: str,
    game_date: date,
    stats: dict[str, float],
    status: str,
) -> list[dict]:
    hits = stats.get("H", 0.0)
    runs = stats.get("R", 0.0)
    rbis = stats.get("RBI", 0.0)
    doubles = stats.get("2B", 0.0)
    triples = stats.get("3B", 0.0)
    home_runs = stats.get("HR", 0.0)
    values = {
        "At Bats": stats.get("AB", 0.0),
        "Plate Appearances": stats.get("PA", stats.get("AB", 0.0) + stats.get("BB", 0.0) + stats.get("HBP", 0.0)),
        "Hits": hits,
        "Runs": runs,
        "RBIs": rbis,
        "Home Runs": home_runs,
        "Singles": max(0.0, hits - doubles - triples - home_runs),
        "Doubles": doubles,
        "Triples": triples,
        "Total Bases": stats.get("TB", hits + doubles + (2 * triples) + (3 * home_runs)),
        "Walks": stats.get("BB", 0.0),
        "Stolen Bases": stats.get("SB", 0.0),
        "Hit By Pitch": stats.get("HBP", 0.0),
        "Strikeouts": stats.get("SO", stats.get("K", 0.0)),
        "Hits + Runs + RBIs": hits + runs + rbis,
    }
    return [_row(player, team, "MLB", stat, game, game_date, actual, status) for stat, actual in values.items()]


def _baseball_pitching_rows(
    player: str,
    team: str,
    game: str,
    game_date: date,
    stats: dict[str, float],
    athlete_row: dict,
    status: str,
) -> list[dict]:
    outs = _innings_to_outs(stats.get("IP", 0.0))
    earned_runs = stats.get("ER", 0.0)
    strikeouts = stats.get("K", 0.0)
    decision = " ".join(str(note.get("text") or "") for note in athlete_row.get("notes", []))
    won = decision.strip().upper().startswith("W,")
    quality_start = bool(athlete_row.get("starter")) and outs >= 18 and earned_runs <= 3
    fantasy_points = (
        (6 if won else 0)
        + (4 if quality_start else 0)
        - (3 * earned_runs)
        + (3 * strikeouts)
        + outs
    )
    values = {
        "Points": fantasy_points,
        "Fantasy Score": fantasy_points,
        "Pitcher Fantasy Score": fantasy_points,
        "Pitcher Strikeouts": strikeouts,
        "Strikeouts": strikeouts,
        "Pitching Outs": outs,
        "Outs Recorded": outs,
        "Earned Runs": earned_runs,
        "Hits Allowed": stats.get("H", 0.0),
        "Pitching Walks": stats.get("BB", 0.0),
        "Pitches": stats.get("PC", stats.get("PITCHES", 0.0)),
        "Batters Faced": stats.get("BF", 0.0),
    }
    return [_row(player, team, "MLB", stat, game, game_date, actual, status) for stat, actual in values.items()]


def _innings_to_outs(value: Any) -> int:
    try:
        innings = float(value or 0)
    except (TypeError, ValueError):
        return 0
    whole = int(innings)
    partial = int(round((innings - whole) * 10))
    return (whole * 3) + max(0, min(2, partial))


def _parse_basketball_summary(
    summary: dict, sport: str, game_date: date, row_status: str = "played",
    *, rejections: list[tuple[dict, PlausibilityResult, str]] | None = None,
) -> list[dict]:
    rows: list[dict] = []
    matchup = _matchup(summary)
    for team_group in summary.get("boxscore", {}).get("players", []):
        team = team_group.get("team", {})
        team_abbr = team.get("abbreviation", "")
        for stat_group in team_group.get("statistics", []):
            labels = stat_group.get("names") or stat_group.get("labels") or []
            for athlete_row in stat_group.get("athletes", []):
                athlete = athlete_row.get("athlete", {})
                player = athlete.get("displayName", "")
                if not player:
                    continue
                if sport == "NCAAM" and ("@" not in matchup or not team_abbr or not athlete.get("id")):
                    continue
                if athlete_row.get("didNotPlay"):
                    rows.extend(_with_athlete_identity(_dnp_rows(player, team_abbr, sport, matchup, game_date), athlete))
                    continue
                if sport == "NCAAM":
                    raw = {str(label).upper(): str(value).strip()
                           for label, value in zip(labels, athlete_row.get("stats", []), strict=False)}
                    if (not all(raw.get(key, "").isascii() and raw[key].isdecimal()
                                       for key in ("MIN", "PTS", "REB", "AST"))
                            or int(raw["MIN"]) <= 0):
                        continue
                    points, rebounds, assists = (int(raw[key]) for key in ("PTS", "REB", "AST"))
                    core = {
                        "Points": points, "Rebounds": rebounds, "Assists": assists,
                        "Points + Rebounds": points + rebounds,
                        "Points + Assists": points + assists,
                        "Rebounds + Assists": rebounds + assists,
                        "Points + Rebounds + Assists": points + rebounds + assists,
                    }
                    rows.extend(_with_athlete_identity([
                        _row(player, team_abbr, sport, stat, matchup, game_date, actual, row_status)
                        for stat, actual in core.items()
                    ], athlete))
                    continue
                stats = _stats_by_label(labels, athlete_row.get("stats", []))
                if sport == "NBA" and row_status == "played" and not any(value > 0 for value in stats.values()):
                    # ESPN sometimes lists an unused athlete without setting didNotPlay.
                    # No recorded participation is safer than a fabricated zero final.
                    if rejections is not None:
                        rejections.append(({
                            "provider": "ESPN", "player": player, "sport": sport,
                            "stat": "Points", "game": matchup, "game_date": game_date.isoformat(),
                            "provider_player_id": str(athlete.get("id") or ""),
                            "original_athlete_row": athlete_row,
                        }, PlausibilityResult(
                            valid=False, sport=sport, stat="Points", line=0.0,
                            reason="NBA box score has no positive minutes or recorded stat; participation is unverified.",
                        ), "ESPN"))
                    continue
                athlete_rows = _with_athlete_identity(
                    _basketball_stat_rows(player, team_abbr, sport, matchup, game_date, stats, row_status),
                    athlete,
                )
                if sport == "NBA" and row_status == "played" and stats.get("MIN", 0) > 0:
                    opportunity = _nba_offensive_opportunity(labels, athlete_row.get("stats", []))
                    if opportunity is not None:
                        for row in athlete_rows:
                            if row["stat"] in {"Points", "Rebounds", "Assists"}:
                                row["offensive_opportunity"] = opportunity
                rows.extend(athlete_rows)
    return rows


def _attach_nba_team_opportunity(summary: dict, rows: list[dict], period: object) -> None:
    totals = _nba_team_opportunity(summary, scoreboard_period=period)
    by_abbr = {}
    for group in (summary.get("boxscore") or {}).get("players") or []:
        team = group.get("team") or {}
        abbr = str(team.get("abbreviation") or "")
        if abbr:
            by_abbr[abbr] = totals.get(str(team.get("id") or "")) if abbr not in by_abbr else None
    for row in rows:
        team_totals = by_abbr.get(row.get("team"))
        if "offensive_opportunity" in row and team_totals is not None:
            row["team_offensive_opportunity"] = team_totals


def _nba_team_opportunity(summary: dict, *, scoreboard_period: object = None) -> dict[str, dict]:
    competitions = (summary.get("header") or {}).get("competitions") or []
    period = (competitions[0].get("status") or {}).get("period") if len(competitions) == 1 else None
    if period is None:
        period = scoreboard_period
    elif scoreboard_period is not None and period != scoreboard_period:
        return {}
    if type(period) is not int or not 4 <= period <= 8:
        return {}
    teams = (summary.get("boxscore") or {}).get("teams") or []
    ids = [str((team.get("team") or {}).get("id") or "") for team in teams]
    if len(ids) != 2 or not all(ids) or len(set(ids)) != 2:
        return {}
    result = {}
    for team_id, team in zip(ids, teams, strict=True):
        stats = {row.get("name"): row.get("displayValue") for row in team.get("statistics") or []}
        totals = _nba_offensive_opportunity(
            ["FG", "FT", "TO"],
            [stats.get("fieldGoalsMade-fieldGoalsAttempted"),
             stats.get("freeThrowsMade-freeThrowsAttempted"), stats.get("turnovers")],
            max_value=200,
        )
        if totals is not None:
            result[team_id] = {**totals, "team_id": team_id, "game_minutes": 48 + 5 * (period - 4)}
    return result


def _nba_offensive_opportunity(labels: list, values: list, *, max_value: int = 99) -> dict | None:
    raw = {str(label).upper(): str(value).strip() for label, value in zip(labels, values, strict=False)}

    def attempts(key: str) -> int | None:
        parts = raw.get(key, "").replace("/", "-").split("-")
        if len(parts) != 2 or not all(p.isascii() and p.isdecimal() and len(p) <= 3 for p in parts):
            return None
        made, attempted = map(int, parts)
        return attempted if made <= attempted <= max_value else None

    shots, free_throws = attempts("FG"), attempts("FT")
    turnovers = raw.get("TO", "")
    if shots is None or free_throws is None or not (
        turnovers.isascii() and turnovers.isdecimal() and len(turnovers) <= 3 and int(turnovers) <= max_value
    ):
        return None
    return {"field_goal_attempts": shots, "free_throw_attempts": free_throws, "turnovers": int(turnovers)}


def _basketball_stat_rows(
    player: str,
    team: str,
    sport: str,
    game: str,
    game_date: date,
    stats: dict[str, float],
    status: str = "played",
) -> list[dict]:
    points = stats.get("PTS", 0.0)
    rebounds = stats.get("REB", 0.0)
    assists = stats.get("AST", 0.0)
    steals = stats.get("STL", 0.0)
    blocks = stats.get("BLK", 0.0)
    turnovers = stats.get("TO", 0.0)
    threes, three_attempts = _shooting_pair(stats, "3PT", "3PM", "3PA")
    field_goals, field_goal_attempts = _shooting_pair(stats, "FG", "FGM", "FGA")
    free_throws, free_throw_attempts = _shooting_pair(stats, "FT", "FTM", "FTA")
    double_digit_categories = sum(value >= 10 for value in (points, rebounds, assists, steals, blocks))
    fantasy_score = points + (1.2 * rebounds) + (1.5 * assists) + (3.0 * blocks) + (3.0 * steals) - turnovers

    values = {
        "Minutes": stats.get("MIN", 0.0),
        "Points": points,
        "Rebounds": rebounds,
        "Assists": assists,
        "Steals": steals,
        "Blocks": blocks,
        "Turnovers": turnovers,
        "Fantasy Score": round(fantasy_score, 2),
        "3-Pointers Made": threes,
        "3-Pointers Attempted": three_attempts,
        "Field Goals Made": field_goals,
        "Field Goals Attempted": field_goal_attempts,
        "Free Throws Made": free_throws,
        "Free Throws Attempted": free_throw_attempts,
        "2-Pointers Made": max(0.0, field_goals - threes),
        "2-Pointers Attempted": max(0.0, field_goal_attempts - three_attempts),
        "Offensive Rebounds": stats.get("OREB", 0.0),
        "Defensive Rebounds": stats.get("DREB", 0.0),
        "PRA": points + rebounds + assists,
        "Points + Rebounds + Assists": points + rebounds + assists,
        "Points+Rebounds+Assists": points + rebounds + assists,
        "Points + Rebounds": points + rebounds,
        "Points+Rebounds": points + rebounds,
        "Points + Assists": points + assists,
        "Points+Assists": points + assists,
        "Rebounds + Assists": rebounds + assists,
        "Rebounds+Assists": rebounds + assists,
        "Steals + Blocks": steals + blocks,
        "Steals+Blocks": steals + blocks,
        "Double Doubles": 1.0 if double_digit_categories >= 2 else 0.0,
        "Triple Doubles": 1.0 if double_digit_categories >= 3 else 0.0,
    }
    return [
        _row(player, team, sport, stat, game, game_date, actual, status)
        for stat, actual in values.items()
    ]


def _dnp_rows(player: str, team: str, sport: str, game: str, game_date: date) -> list[dict]:
    stats = [
        "Points",
        "Rebounds",
        "Assists",
        "Steals",
        "Blocks",
        "Turnovers",
        "Fantasy Score",
        "3-Pointers Made",
        "3-Pointers Attempted",
        "Field Goals Made",
        "Field Goals Attempted",
        "Free Throws Made",
        "Free Throws Attempted",
        "2-Pointers Made",
        "2-Pointers Attempted",
        "Offensive Rebounds",
        "Defensive Rebounds",
        "PRA",
        "Points + Rebounds + Assists",
        "Points+Rebounds+Assists",
        "Points + Rebounds",
        "Points+Rebounds",
        "Points + Assists",
        "Points+Assists",
        "Rebounds + Assists",
        "Rebounds+Assists",
        "Steals + Blocks",
        "Steals+Blocks",
        "Double Doubles",
        "Triple Doubles",
    ]
    return [_row(player, team, sport, stat, game, game_date, 0.0, "dnp") for stat in stats]


def _row(
    player: str,
    team: str,
    sport: str,
    stat: str,
    game: str,
    game_date: date,
    actual: float,
    status: str,
) -> dict:
    return {
        "player": player,
        "team": team,
        "sport": sport,
        "stat": stat,
        "game": game,
        "game_date": game_date.isoformat(),
        "actual": round(float(actual), 2),
        "status": status,
        "source": "espn",
        "player_provider": "espn",
    }


def _with_athlete_identity(rows: list[dict], athlete: dict) -> list[dict]:
    provider_id = str(athlete.get("id") or athlete.get("uid") or "").strip()
    for row in rows:
        row["provider_player_id"] = provider_id
    return rows


def _stats_by_label(labels: Iterable[str], values: Iterable[Any]) -> dict[str, float]:
    stats: dict[str, float] = {}
    for label, value in zip(labels, values, strict=False):
        key = str(label).upper()
        if key in {"FG", "3PT", "3FG", "FT"}:
            made, attempted = _made_attempted(value)
            stats[key] = made
            prefix = "3P" if key in {"3PT", "3FG"} else key
            stats[f"{prefix}M"] = made
            stats[f"{prefix}A"] = attempted
        else:
            stats[key] = _numeric(value)
    return stats


def _shooting_pair(stats: dict[str, Any], raw_key: str, made_key: str, attempted_key: str) -> tuple[float, float]:
    raw = stats.get(raw_key)
    if raw is not None and ("-" in str(raw) or "/" in str(raw)):
        return _made_attempted(raw)
    return _numeric(stats.get(made_key, raw)), _numeric(stats.get(attempted_key, 0.0))


def _numeric(value: Any) -> float:
    text = str(value or "0").strip()
    if not text:
        return 0.0
    if "-" in text and not text.startswith("-"):
        return 0.0
    try:
        return float(text.replace("+", ""))
    except ValueError:
        return 0.0


def _made_field_goal(value: Any) -> float:
    text = str(value or "0").strip()
    if "-" in text:
        text = text.split("-", 1)[0]
    return _numeric(text)


def _matchup(summary: dict) -> str:
    competitors = (
        summary.get("header", {})
        .get("competitions", [{}])[0]
        .get("competitors", [])
    )
    away = home = ""
    for competitor in competitors:
        abbr = competitor.get("team", {}).get("abbreviation", "")
        if competitor.get("homeAway") == "away":
            away = abbr
        elif competitor.get("homeAway") == "home":
            home = abbr
    return f"{away}@{home}".strip("@") if away or home else ""


def _event_matchup(event: dict) -> str:
    competition = _first(event.get("competitions", []))
    competitors = competition.get("competitors", []) if competition else []
    away = home = ""
    for competitor in competitors:
        abbr = competitor.get("team", {}).get("abbreviation", "")
        if competitor.get("homeAway") == "away":
            away = abbr
        elif competitor.get("homeAway") == "home":
            home = abbr
    return f"{away}@{home}".strip("@") if away or home else ""


def _entry_date(entry: dict) -> date:
    placed_at = entry.get("placed_at")
    if isinstance(placed_at, str) and placed_at:
        with suppress(ValueError):
            placed_at = datetime.fromisoformat(placed_at.replace("Z", "+00:00"))
    if isinstance(placed_at, datetime):
        if placed_at.tzinfo is None:
            placed_at = placed_at.replace(tzinfo=UTC)
        return placed_at.astimezone(_SLATE_TIME_ZONE).date()
    return date.today()


def _entry_dates(entries: list[dict]) -> list[date]:
    dates: set[date] = set()
    for entry in entries:
        # Placement time is an immutable anchor. A provider rematch can otherwise
        # overwrite game_time and make every later refresh search only the wrong date.
        dates.add(_entry_date(entry))
        prop_dates: set[date] = set()
        for prop in entry.get("props", []):
            game_time = str(prop.get("game_time") or "").strip()
            if not game_time:
                continue
            try:
                parsed = datetime.fromisoformat(game_time.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=UTC)
                prop_dates.add(parsed.astimezone(_SLATE_TIME_ZONE).date())
            except ValueError:
                continue
        dates.update(prop_dates)
    return sorted(dates)


def _entries_for_sport(entries: list[dict], sport: str) -> list[dict]:
    filtered = []
    for entry in entries:
        props = [
            prop for prop in entry.get("props", [])
            if str(prop.get("sport") or "").upper() == sport.upper()
        ]
        if props:
            filtered.append({**entry, "props": props})
    return filtered


def _date_window(dates: list[date], lookback_days: int) -> list[date]:
    if not dates:
        dates = [date.today()]
    window = set(dates)
    for day in dates:
        for offset in range(1, lookback_days + 1):
            window.add(day - timedelta(days=offset))
            window.add(day + timedelta(days=offset))
    return sorted(window)


def _first(items: list[dict]) -> dict:
    return items[0] if items else {}
