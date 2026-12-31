from datetime import date
from types import SimpleNamespace

from data.providers import college_basketball_data as cbbd


def test_crosscheck_only_counts_final_id_and_name_matched_box_scores(monkeypatch):
    monkeypatch.setenv("CBBD_API_KEY", "test-key")
    requests = []

    def fetch(url, **kwargs):
        requests.append(url)
        assert kwargs["headers"]["Authorization"] == "Bearer test-key"
        assert "test-key" not in kwargs["cache_key"]
        if "/games/players?" not in url:
            return SimpleNamespace(data=[{"id": 17, "sourceId": "espn-game", "status": "final"}])
        return SimpleNamespace(data=[{"gameId": 17, "players": [
            {"athleteSourceId": "42", "name": "Test Player", "minutes": 30,
             "points": 18, "rebounds": {"total": 0}, "assists": 4},
        ]}])

    monkeypatch.setattr(cbbd, "get_json", fetch)
    base = {"provider_event_id": "espn-game", "provider_player_id": "42",
            "player": "Test Player", "status": "played"}
    report = cbbd.crosscheck_day(date(2026, 11, 30), [
        base | {"stat": "Rebounds", "actual": 0},
        base | {"stat": "Points", "actual": 19},
        base | {"stat": "Assists", "actual": 4, "player": "Different Player"},
    ])
    assert (report["agreed"], report["disagreed"], report["unmatched"]) == (1, 1, 1)
    assert report["unmatched_details"][0]["reason"] == "player_name_differs_for_same_id"
    assert report["unmatched_details"][0]["cbbd_player"] == "Test Player"
    assert report["unmatched_details"][0]["cbbd_actual"] == 4
    assert len(requests) == 2
