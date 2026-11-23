from datetime import date

from web.application.past_hits_service import past_hits_card


def test_past_hits_checks_exact_line_excludes_pushes_and_limits_same_game():
    day = date(2026, 11, 21)
    players = ["A", "B", "C", "D", "E"]
    hits = [{"player": name, "stat": "Points", "direction": "Over", "line": 10.5,
             "actual": 16, "game": "X @ Y", "final_source": "espn"} for name in players]
    offers = [{"player": name, "stat": "Points", "direction": "Over",
               "line": 25 if name == "E" else 15, "game": "X @ Y" if name != "D" else "W @ Z"}
              for name in players]
    history = [{"game_date": f"2026-11-{index:02d}", "source": "espn", "game": "X @ Y",
                "status": "played", "actual": actual} for index, actual in enumerate([16, 16, 17, 18, 13, 15], 1)]
    history.append({**history[0], "game_date": day.isoformat(), "actual": 99})
    get_history = lambda *_args: history
    card = past_hits_card(hits, offers, get_history, sport="NBA", legs=3, day=day)
    assert card["entry_mode"] == "paper"
    assert [prop["player"] for prop in card["props"]] == ["A", "B", "D"]
    evidence = card["props"][0]["past_hits_evidence"]
    assert (evidence["wins"], evidence["decisions"], evidence["pushes"], evidence["previous_line"]) == (4, 5, 1, 10.5)
    assert not past_hits_card(hits, offers, get_history, sport="NBA", legs=4, day=day)["props"]
