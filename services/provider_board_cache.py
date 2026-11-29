"""Persist normalized provider boards for local, read-only startup recovery."""
from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

_ROOT = Path(".edgeiq_cache/provider_boards")
_MAX_AGE = timedelta(minutes=30)


def _path(platform: str, sport: str | None) -> Path:
    key = hashlib.sha256(f"{platform}:{sport or '*'}".encode()).hexdigest()[:24]
    return _ROOT / f"{key}.json"


def save_provider_board(platform: str, sport: str | None, rows: list[dict]) -> None:
    clean = [row for row in rows if not row.get("stale") and not row.get("_generator_pool_source")]
    if not clean:
        return
    path = _path(platform, sport)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump({"saved_at": datetime.now(UTC).isoformat(), "offers": clean}, stream, default=str)
            stream.flush()
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def load_provider_board(platform: str, sport: str | None, now: datetime | None = None) -> list[dict]:
    reference = now or datetime.now(UTC)
    for scope in (sport, None) if sport else (None,):
        try:
            payload = json.loads(_path(platform, scope).read_text(encoding="utf-8"))
            captured = datetime.fromisoformat(payload["saved_at"])
            if captured.tzinfo is None or not timedelta(0) <= reference - captured <= _MAX_AGE:
                continue
            offers = payload["offers"]
            rows = [
                {**row, "_generator_pool_source": "saved_provider_board", "provider_board_saved_at": captured.isoformat()}
                for row in offers if isinstance(row, dict)
                and (not sport or str(row.get("league") or row.get("sport") or "").upper() == sport)
            ]
            if rows:
                return rows
        except (OSError, KeyError, TypeError, ValueError):
            continue
    return []
