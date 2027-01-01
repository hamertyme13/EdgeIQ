from unittest.mock import Mock

import pytest

from data.providers import nba_dnp
from repository.repositories.entry_repository import EntryRepository


@pytest.mark.parametrize("completed,appeared,status,expected", [
    (True, False, "Out", True),
    (False, False, "Out", False),
    (True, True, "Out", False),
    (True, False, "Questionable", False),
    (True, False, "Incomplete", False),
])
def test_missing_player(monkeypatch, completed, appeared, status, expected):
    event = {"id": "1", "date": "2026-01-02T00:00Z", "status": {"period": 4, "type": {"completed": completed}},
             "competitions": [{"competitors": [{"homeAway": "away", "team": {"abbreviation": "NO"}},
                                               {"homeAway": "home", "team": {"abbreviation": "DET"}}]}]}
    other = dict(event, id="2", competitions=[])
    monkeypatch.setattr(nba_dnp.espn, "_scoreboard", Mock(return_value={"events": [other, event]}))
    groups = []
    for code, name in [("NO", "New Orleans Pelicans"), ("DET", "Detroit Pistons")]:
        players = [{"athlete": {"displayName": str(i)}, "stats": ["48"]} for i in range(5)]
        if status == "Incomplete":
            players[0]["stats"] = ["10"]
        if appeared and code == "NO":
            players.append({"athlete": {"displayName": "Saddiq Bey"}})
        groups.append({"team": {"abbreviation": code, "displayName": name},
                       "statistics": [{"athletes": players, "labels": ["MIN"]}]})
    monkeypatch.setattr(nba_dnp.espn, "_summary", Mock(return_value={"boxscore": {"players": groups}}))
    monkeypatch.setattr(nba_dnp.espn, "_matchup", Mock(return_value="NO@DET"))
    report = f"01/01/2026 07:00 (ET) NOP@DET New Orleans Pelicans Bey, Saddiq {status} Illness"
    if status == "Incomplete":
        report = report.replace(status, "Out")
    monkeypatch.setattr(nba_dnp, "_report", Mock(return_value=("url", report)))
    prop = {"sport": "NBA", "game_time": "2026-01-01T19:00:00-05:00", "game": "NOP @ DET",
            "team": "NOP", "player": "Saddiq Bey"}
    final = nba_dnp.confirmed_dnp(prop, {})
    assert nba_dnp.espn._summary.call_count == int(completed)
    assert bool(final) == expected
    if final:
        assert final["status"] == "dnp" and final["actual"] is None


@pytest.mark.parametrize("style", ["standard", "flex"])
def test_two_pick_refund(style):
    assert EntryRepository._settlement_profit(
        "Loss", 10, 3, 2, 1, platform="PrizePicks", payout_type=style,
        leg_results=[{"result": "Loss"}, {"result": "DNP"}],
    ) == ("Push", 0.0)


def test_regrade_prefers_new_final_over_stored_dnp(monkeypatch):
    from web import app

    leg = {"sport": "NBA", "stat": "Points", "player": "Saddiq Bey", "final_result": "DNP",
           "final_status": "dnp", "final_source": "nba_injury_report", "actual": None}
    lookup = Mock(return_value=None)
    monkeypatch.setattr(app, "_usable_final_stat_for_entry", lookup)
    monkeypatch.setattr(app, "_settlement_offer_schedule_conflict", Mock(return_value=False))
    assert app._confirmed_final_stat_for_entry(leg, {})["status"] == "dnp"
    lookup.return_value = {"status": "played", "actual": 12, "source": "espn"}
    assert app._confirmed_final_stat_for_entry(leg, {}) == lookup.return_value
    lookup.return_value = None
    assert app._confirmed_final_stat_for_entry(dict(leg, final_source="manual"), {}) is None
