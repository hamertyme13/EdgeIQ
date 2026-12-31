"""Local, time-limited hold shared by the desktop and scheduled workers."""

import json
from datetime import UTC, datetime
from pathlib import Path


def actor_runs_paused() -> bool:
    path = Path(__file__).resolve().parents[2] / ".edgeiq_cache" / "apify-pause-until"
    try:
        return datetime.now(UTC) < datetime.fromisoformat(path.read_text().strip())
    except FileNotFoundError:
        return False
    except (OSError, ValueError, TypeError):
        return True


def limit_path(cache: Path) -> Path:
    return cache.with_suffix(".limit.json")


def plan_limited(cache: Path) -> bool:
    return limit_path(cache).exists()


def detect_limit(cache: Path, items: list) -> bool:
    if not any(isinstance(row, dict) and (
        row.get("limit_reached") is True
        or ("free plan" in str(row.get("_warning", "")).lower()
            and "used all" in str(row.get("_warning", "")).lower())
    ) for row in items):
        return False
    cache.parent.mkdir(parents=True, exist_ok=True)
    limit_path(cache).touch()
    return True


def actor_health(cache: Path) -> dict:
    last_success = None
    count = 0
    for path in cache.parent.glob(f"{cache.stem}*.json"):
        if path != cache and not path.name.startswith(cache.stem + "_"):
            continue
        try:
            payload = json.loads(path.read_text())
            rows = payload["rows"]
            stamp = datetime.fromtimestamp(float(payload["saved_at"]), UTC)
            if rows and (last_success is None or stamp > last_success):
                last_success, count = stamp, len(rows)
        except (OSError, ValueError, TypeError, KeyError, OverflowError):
            continue
    return {
        "plan_limit_reached": plan_limited(cache),
        "runs_paused": actor_runs_paused(),
        "last_success_at": last_success.isoformat() if last_success else None,
        "last_success_count": count,
    }
