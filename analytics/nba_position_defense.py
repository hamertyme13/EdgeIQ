"""Shadow NBA Points adjustment from verified, position-tagged box scores."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from statistics import mean


@dataclass(frozen=True)
class PositionBoxScore:
    game_id: str
    player_id: str
    defense_team_id: str
    position_group: str
    final_at: datetime
    position_observed_at: datetime
    points: float
    minutes: float
    verified: bool


def position_defense_shadow(
    rows: list[PositionBoxScore], *, opponent_id: str, position_group: str,
    as_of: datetime, base_projection: float, min_games: int = 10,
) -> dict:
    """Compare opponent scoring allowed per minute to other teams on the same basis."""
    groups: dict[tuple[str, str], list[PositionBoxScore]] = defaultdict(list)
    unique: dict[tuple[str, str], PositionBoxScore] = {}
    conflicts: set[tuple[str, str]] = set()
    for row in rows:
        if not (
            row.verified and row.game_id and row.player_id and row.defense_team_id
            and row.position_group == position_group and position_group in {"G", "F", "C"}
            and row.final_at < as_of and row.position_observed_at < as_of
            and 0 < row.minutes <= 70 and 0 <= row.points <= 100
        ):
            continue
        key = (row.game_id, row.player_id)
        if key in unique and unique[key] != row:
            conflicts.add(key)
        unique[key] = row
    for key, row in unique.items():
        if key not in conflicts:
            groups[(row.defense_team_id, row.game_id)].append(row)
    rates: dict[str, list[float]] = defaultdict(list)
    for (team, _), appearances in groups.items():
        rates[team].append(sum(row.points for row in appearances) / sum(row.minutes for row in appearances))
    opponent = rates.get(opponent_id, [])
    peers = [mean(games) for team, games in rates.items() if team != opponent_id and len(games) >= min_games]
    baseline = mean(peers) if peers else 0.0
    result = {
        "shadow_only": True, "version": "nba-points-position-defense-v1",
        "opponent_games": len(opponent), "comparison_teams": len(peers),
        "position_group": position_group, "projection": None,
        "reason": "insufficient_verified_position_coverage",
    }
    if len(opponent) < min_games or len(peers) < 5 or baseline <= 0:
        return result
    relative = mean(opponent) / baseline - 1
    # Shrink small samples and cap the experimental adjustment at five percent.
    adjustment = max(-0.05, min(0.05, relative * len(opponent) / (len(opponent) + 20)))
    return {**result, "projection": round(base_projection * (1 + adjustment), 2),
            "adjustment": round(adjustment, 4), "reason": "shadow_estimate"}
