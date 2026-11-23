"""Recent official NBA team evidence for pregame board identity checks."""

from __future__ import annotations

from datetime import date, datetime, timedelta

from repository.database import SessionLocal
from repository.models.final_player_stat_model import FinalPlayerStatModel
from utils.entity_normalization import canonical_person_key


def recent_official_nba_teams(game_day: date, *, as_of: datetime) -> dict[str, list[dict]]:
    """Read bounded prior ESPN player-game rows without using post-capture evidence."""
    start = (game_day - timedelta(days=21)).isoformat()
    with SessionLocal() as session:
        rows = (
            session.query(
                FinalPlayerStatModel.player,
                FinalPlayerStatModel.team,
                FinalPlayerStatModel.game_date,
                FinalPlayerStatModel.imported_at,
            )
            .filter(
                FinalPlayerStatModel.sport == "NBA",
                FinalPlayerStatModel.stat == "Points",
                FinalPlayerStatModel.source == "espn",
                FinalPlayerStatModel.status == "played",
                FinalPlayerStatModel.game_date >= start,
                FinalPlayerStatModel.game_date < game_day.isoformat(),
                FinalPlayerStatModel.imported_at < as_of.replace(tzinfo=None),
            )
            .all()
        )
    result: dict[str, list[dict]] = {}
    for row in rows:
        key = canonical_person_key(row.player)
        if key and row.team:
            result.setdefault(key, []).append({
                "team": row.team, "game_date": row.game_date,
                "imported_at": row.imported_at,
            })
    return result
