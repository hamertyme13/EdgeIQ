from datetime import date

from data.providers import espn
from web.app import _end_to_end_prop_eligibility


def test_ncaam_fetch_uses_only_completed_box_scores(monkeypatch):
    def event(event_id, completed):
        return {"id": event_id, "competitions": [{"status": {"type": {"completed": completed}}}]}

    monkeypatch.setattr(espn, "_scoreboard", lambda *_: {
        "events": [event("final", True), event("live", False)],
    })

    def summary(path, event_id, **kwargs):
        assert path == "basketball/mens-college-basketball"
        assert event_id == "final"
        return {
            "header": {"competitions": [{"competitors": [
                {"homeAway": "away", "team": {"abbreviation": "DUKE"}},
                {"homeAway": "home", "team": {"abbreviation": "UNC"}},
            ]}]},
            "boxscore": {"players": [{
                "team": {"abbreviation": "DUKE"},
                "statistics": [{
                    "names": ["MIN", "PTS", "REB", "AST"],
                    "athletes": [
                        {"athlete": {"id": "1", "displayName": "Valid Player"}, "stats": ["31", "18", "7", "0"]},
                        {"athlete": {"id": "2", "displayName": "Missing Value"}, "stats": ["25", "18", "--", "2"]},
                        {"athlete": {"id": "3", "displayName": "Unused Player"}, "stats": ["0", "0", "0", "0"]},
                    ],
                }],
            }]},
        }

    monkeypatch.setattr(espn, "_summary", summary)
    rows = espn.fetch_final_stats("NCAAM", date(2026, 11, 30))
    assert len(rows) == 7
    assert {row["player"] for row in rows} == {"Valid Player"}
    assert {row["game"] for row in rows} == {"DUKE@UNC"}
    assert {row["stat"]: row["actual"] for row in rows}["Points + Rebounds + Assists"] == 25


def test_ncaam_offer_eligibility_retains_market_and_context_checks():
    prop = {"sport": "NCAAM", "stat": "PRA", "player": "Valid Player", "line": 24.5,
            "game": "DUKE@UNC", "game_time": "2026-11-30T21:00:00Z"}
    assert _end_to_end_prop_eligibility(prop)["eligible"]
    assert not _end_to_end_prop_eligibility(prop | {"stat": "Fantasy Score"})["eligible"]
    assert not _end_to_end_prop_eligibility(prop | {"game_time": ""})["eligible"]
