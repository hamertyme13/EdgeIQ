from types import SimpleNamespace

from data.providers import balldontlie


def test_starting_positions_use_exact_game_and_lineup_slot(monkeypatch):
    monkeypatch.setenv("BALLDONTLIE_API_KEY", "fixture")
    starter = {"game_id": 123, "starter": True, "position": "PG",
               "player": {"id": 10, "position": "C"}, "team": {"id": 3}}
    conflicting = {**starter, "player": {"id": 11}}
    payload = {"data": [starter, starter, conflicting, {**conflicting, "position": "F"},
                        {**starter, "player": {"id": 12, "position": "C"}, "position": ""},
                        {**starter, "game_id": 999}, {**starter, "starter": False}]}
    monkeypatch.setattr(balldontlie, "get_json", lambda *args, **kwargs: SimpleNamespace(data=payload))
    assert balldontlie.fetch_nba_starting_positions(123) == [
        {"game_id": 123, "player_id": 10, "team_id": 3, "position_group": "G"}
    ]
