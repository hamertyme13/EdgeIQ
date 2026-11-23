"""Read-only evaluation of locked workload-market forecasts."""

from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from math import isfinite
from zoneinfo import ZoneInfo

from utils.entity_normalization import canonical_matchup_key, canonical_person_key

MIN_OUTCOMES = 30
MIN_DATES = 5
WORKLOAD_FINAL_SOURCES = frozenset({"espn", "mlb_statsapi", "nhl_api", "statshawk"})
SHADOW_FINAL_WAIT = timedelta(hours=4)


def _utc(value: object) -> datetime | None:
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return stamp.replace(tzinfo=UTC) if stamp.tzinfo is None else stamp.astimezone(UTC)


def workload_shadow_report(rows: list[dict], *, now: datetime | None = None) -> list[dict]:
    current_time = now or datetime.now(UTC)
    versions = defaultdict(list)
    for row in rows:
        versions[row["model_version"]].append(row)
    reports = []
    for version, records in sorted(versions.items()):
        statuses = Counter(row["status"] for row in records)
        pending_starts = [_utc(row.get("game_time")) for row in records if row["status"] == "shadow_pending"]
        check_times = [start + SHADOW_FINAL_WAIT for start in pending_starts if start is not None]
        future_checks = [check for check in check_times if check > current_time]
        evidence = {}
        excluded = 0
        for row in records:
            if row["status"] not in {"Win", "Loss"}:
                continue
            predicted, start, settled = (_utc(row.get(key)) for key in ("predicted_at", "game_time", "settled_at"))
            probability, actual, line = (row.get(key) for key in ("probability", "actual", "line"))
            player, game = canonical_person_key(row.get("player")), canonical_matchup_key(row.get("game"))
            direction = str(row.get("direction") or "").lower()
            if (not predicted or not start or not settled or not predicted < start <= settled
                    or any(value is None or not isfinite(value) for value in (probability, actual, line))
                    or not 0 <= probability <= 100 or not player or "@" not in game
                    or direction not in {"over", "under"} or actual == line
                    or (row["status"] == "Win") != ((actual > line) == (direction == "over"))
                    or str(row.get("outcome_source") or "").strip().lower() not in WORKLOAD_FINAL_SOURCES):
                excluded += 1
                continue
            key = (player, game, start)
            current = evidence.get(key)
            if current is None or predicted < current[0]:
                evidence[key] = (predicted, probability / 100, row["status"] == "Win")
        dates = {key[2].astimezone(ZoneInfo("America/New_York")).date() for key in evidence}
        ready = len(evidence) >= MIN_OUTCOMES and len(dates) >= MIN_DATES
        scores = list(evidence.values())
        reports.append({
            "model_version": version, "statuses": dict(statuses), "excluded": excluded,
            "settlement_readiness": {
                "due": len(check_times) - len(future_checks),
                "waiting_for_window": len(future_checks),
                "missing_start": len(pending_starts) - len(check_times),
                "next_window_opens": min(future_checks).isoformat() if future_checks else None,
            },
            "duplicate_decisions": statuses["Win"] + statuses["Loss"] - excluded - len(scores),
            "verified_outcomes": len(scores), "game_dates": len(dates),
            "first_game_date": min(dates).isoformat() if dates else None,
            "last_game_date": max(dates).isoformat() if dates else None,
            "minimum_outcomes": MIN_OUTCOMES, "minimum_dates": MIN_DATES,
            "status": "descriptive_only" if ready else "collecting_evidence",
            "brier": round(sum((p - hit) ** 2 for _, p, hit in scores) / len(scores), 4) if ready else None,
            "coin_flip_brier": 0.25 if ready else None,
            "mean_probability_pct": round(100 * sum(p for _, p, _ in scores) / len(scores), 1) if ready else None,
            "observed_hit_pct": round(100 * sum(hit for _, _, hit in scores) / len(scores), 1) if ready else None,
        })
    return reports
