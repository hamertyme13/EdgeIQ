from datetime import date, timedelta

from web.application.simlab_line_test import line_tests


def test_same_games_exact_sides_and_no_recommendation_mutation():
    prop = {"player": "A", "sport": "NBA", "stat": "Rebounds", "platform": "PrizePicks",
            "game": "ATL @ DEN", "game_time": "2025-01-25T02:00:00Z", "direction": "Under",
            "line": 8, "line_offer_type": "standard", "provider_event_id": "g", "confidence": 61}
    offer = {**prop, "line_offer_type": "goblin", "line": 9.5}
    rows = [{"game_date": str(date(2025, 1, 1) + timedelta(days=i)), "game": "ATL @ DEN",
             "actual": i % 3 + 7, "source": "espn", "status": "played"} for i in range(20)]
    rows.extend([rows[-1], {**rows[-1], "game_date": "2025-01-21", "source": "import"},
                 {**rows[-1], "game_date": "2025-01-22", "status": "dnp"},
                 {**rows[-1], "game_date": "2025-01-24"}])
    result, = line_tests([prop], [offer, offer, {**offer, "line": 8.5, "provider_event_id": "other"},
                                 {**offer, "line": 9}, {**offer, "line": 7}], rows)
    assert len(result["games"]) == 15
    assert result["standard"] == {"hits": 5, "decisions": 10, "pushes": 5, "hit_rate": 50, "line": 8, "forecast": None}
    assert [row["line"] for row in result["discounted_lines"]] == [9, 9.5]
    assert [row["hits"] for row in result["discounted_lines"]] == [10, 15]
    assert prop["confidence"] == 61 and prop["line"] == 8
    assert not line_tests([prop], [{**offer, "allowed_directions": ["Over"]}], rows)[0]["discounted_lines"]
    assert line_tests([prop], [offer], [])[0]["standard"]["hit_rate"] is None
