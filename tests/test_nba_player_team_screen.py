from datetime import UTC, datetime, timedelta

from services.nba_points_shadow_collection import screen_recent_player_teams

CAPTURED = datetime(2026, 11, 14, 14, tzinfo=UTC)


def _offer(team: str) -> dict:
    return {"player": "Example Player", "team": team, "board_observation_id": 42,
            "board_captured_at": CAPTURED.isoformat()}


def _game(team: str, day: str, *, imported: datetime | None = None) -> dict:
    return {"team": team, "game_date": day,
            "imported_at": imported or CAPTURED - timedelta(days=1)}


def test_repeated_official_team_conflict_is_held_with_reason():
    accepted, held = screen_recent_player_teams([_offer("MIA")], {
        "exampleplayer": [_game("MIL", "2026-11-12"), _game("MIL", "2026-11-10")],
    })
    assert accepted == []
    assert held[0]["reason"] == "recent_official_player_team_conflict"
    assert held[0]["board_observation_id"] == 42


def test_sparse_and_traded_players_remain_eligible_for_shadow():
    offers = [_offer("MIA")]
    assert screen_recent_player_teams(offers, {
        "exampleplayer": [_game("MIL", "2026-11-12")],
    }) == (offers, [])
    assert screen_recent_player_teams(offers, {
        "exampleplayer": [_game("MIA", "2026-11-12"), _game("MIL", "2026-11-10")],
    }) == (offers, [])


def test_post_capture_team_evidence_cannot_block_offer():
    offers = [_offer("MIA")]
    accepted, held = screen_recent_player_teams(offers, {
        "exampleplayer": [
            _game("MIL", "2026-11-12", imported=CAPTURED + timedelta(hours=1)),
            _game("MIL", "2026-11-10", imported=CAPTURED + timedelta(hours=1)),
        ],
    })
    assert accepted == offers
    assert held == []
