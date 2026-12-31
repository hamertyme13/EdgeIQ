from datetime import date

from data.providers import espn


def test_final_regular_box_score_archives_game_positions_only(monkeypatch):
    game_date = date(2026, 11, 28)
    event = {"id": "123", "season": {"slug": "regular-season"},
             "competitions": [{"status": {"type": {"completed": True}}}]}
    stat_row = {"athlete": {"id": "9"}, "position": {"abbreviation": "PG"}, "stats": ["31:30", "21"]}
    summary = {"boxscore": {"players": [
        {"team": {"id": "1"}, "statistics": [{"labels": ["MIN", "PTS"], "athletes": [
            stat_row,
            {**stat_row, "athlete": {"id": "10", "position": {"abbreviation": "C"}}, "position": None},
            {**stat_row, "athlete": {"id": "11"}, "didNotPlay": True},
        ]}]},
        {"team": {"id": "2"}},
    ]}}
    captured = []
    monkeypatch.setattr(espn, "_scoreboard", lambda *_: {"events": [event]})
    monkeypatch.setattr(espn, "_summary", lambda *_, **__: summary)
    monkeypatch.setattr(espn.ResearchEvidenceRepository, "record_many", captured.extend)
    assert espn.fetch_final_stats("NBA", game_date) == []
    assert captured[0]["payload"] == {"game_id": "123", "appearances": [
        {"player_id": "9", "defense_team_id": "2", "position_group": "G", "points": 21, "minutes": 31.5}
    ]}
    event["competitions"][0]["status"]["type"]["completed"] = False
    espn.fetch_final_stats("NBA", game_date)
    assert len(captured) == 1
