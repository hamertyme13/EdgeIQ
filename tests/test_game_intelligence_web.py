from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import web.application.game_intelligence_service as game_service
from web.application.game_feed_service import matchup_offers
from web.application.game_intelligence_service import game_detail_payload, prop_context_payload, slate_payload
from web.schemas.games import GamePropContextPayload


def test_matchup_offers_filters_sport_matchup_and_eastern_day():
    row = {"player": "Example", "sport": "NBA", "stat": "Points", "line": 10.5,
           "game": "SAS @ LAC", "game_time": "2026-11-20T03:00:00Z"}
    rows = [row, row, {**row, "player": "Other", "game": "NYK @ BOS"},
            {**row, "player": "Tomorrow", "game_time": "2026-11-20T19:00:00Z"},
            {**row, "player": "Other league", "sport": "WNBA"}]
    result = matchup_offers(rows, "NBA", "LA Clippers vs San Antonio Spurs", date(2026, 11, 19))
    assert [offer["player"] for offer in result] == ["Example"]


def test_game_slate_and_detail_use_persisted_snapshots():
    slate = slate_payload("WNBA", refresh=False)
    assert slate["sport"] == "WNBA"
    assert slate["guaranteed"] is False
    if slate["games"]:
        game_id = slate["games"][0]["champion"]["game_id"]
        detail = game_detail_payload(game_id)
        assert detail["game_id"] == game_id
        assert detail["predictions"]


def test_game_slate_shows_schedule_without_inventing_predictions(monkeypatch):
    today = datetime.now(ZoneInfo("America/New_York")).date()
    monkeypatch.setattr(game_service, "latest_slate_predictions", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(game_service, "fetch_game_times", lambda *_args: [
        {"game": "Away @ Home", "game_time": f"{today.isoformat()}T19:00:00-04:00"},
    ])

    slate = slate_payload("MLB", refresh=False)

    assert slate["games"] == []
    assert slate["schedule_status"] == "available"
    assert slate["schedule"][0]["game"] == "Away @ Home"


def test_game_slate_reports_schedule_failure_without_claiming_no_games(monkeypatch):
    monkeypatch.setattr(game_service, "latest_slate_predictions", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(game_service, "fetch_game_times", lambda *_args: (_ for _ in ()).throw(RuntimeError("upstream unavailable")))

    slate = slate_payload("NFL", refresh=False)

    assert slate["schedule_status"] == "unavailable"
    assert slate["games"] == slate["schedule"] == []


def test_game_slate_merges_other_scheduled_games_without_repeating_prediction(monkeypatch):
    today = datetime.now(ZoneInfo("America/New_York")).date()
    monkeypatch.setattr(game_service, "latest_slate_predictions", lambda *_args, **_kwargs: [
        {"champion": {"game": "New York Yankees @ Boston Red Sox"}},
    ])
    monkeypatch.setattr(game_service, "fetch_game_times", lambda *_args: [
        {"game": "NYY@BOS", "away_team": "New York Yankees", "home_team": "Boston Red Sox",
         "game_time": f"{today.isoformat()}T19:00:00-04:00"},
        {"game": "NYM@PHI", "away_team": "New York Mets", "home_team": "Philadelphia Phillies",
         "game_time": f"{today.isoformat()}T20:00:00-04:00"},
    ])

    slate = slate_payload("MLB", refresh=False)

    assert len(slate["games"]) == 1
    assert [row["game"] for row in slate["schedule"]] == ["NYM@PHI"]


def test_game_slate_deduplicates_schedule_only_matchups(monkeypatch):
    today = datetime.now(ZoneInfo("America/New_York")).date()
    monkeypatch.setattr(game_service, "latest_slate_predictions", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(game_service, "fetch_game_times", lambda *_args: [
        {"game": "BOS @ NYK", "game_time": f"{today.isoformat()}T19:00:00-05:00"},
        {"game": "NYK @ BOS", "game_time": f"{today.isoformat()}T19:00:00-05:00"},
    ])

    slate = slate_payload("NBA", refresh=False)

    assert len(slate["schedule"]) == 1


def test_game_slate_deduplicates_one_predicted_game_when_start_time_moves(monkeypatch):
    today = datetime.now(ZoneInfo("America/New_York")).date()
    monkeypatch.setattr(game_service, "latest_slate_predictions", lambda *_args, **_kwargs: [
        {"champion": {"away_team": "Atlanta Hawks", "home_team": "Milwaukee Bucks",
                      "game_start": f"{today.isoformat()}T18:00:00-05:00"}},
    ])
    monkeypatch.setattr(game_service, "fetch_game_times", lambda *_args: [
        {"away_team": "Atlanta Hawks", "home_team": "Milwaukee Bucks",
         "game_time": f"{today.isoformat()}T18:30:00-05:00"},
    ])

    slate = slate_payload("NBA", refresh=False)

    assert len(slate["games"]) == 1
    assert slate["schedule"] == []


def test_game_slate_preserves_second_same_team_game_hours_later(monkeypatch):
    today = datetime.now(ZoneInfo("America/New_York")).date()
    monkeypatch.setattr(game_service, "latest_slate_predictions", lambda *_args, **_kwargs: [
        {"champion": {"away_team": "Atlanta Hawks", "home_team": "Milwaukee Bucks",
                      "game_start": f"{today.isoformat()}T13:00:00-05:00"}},
    ])
    monkeypatch.setattr(game_service, "fetch_game_times", lambda *_args: [
        {"away_team": "Atlanta Hawks", "home_team": "Milwaukee Bucks",
         "game_time": f"{today.isoformat()}T13:30:00-05:00"},
        {"away_team": "Atlanta Hawks", "home_team": "Milwaukee Bucks",
         "game_time": f"{today.isoformat()}T19:00:00-05:00"},
    ])

    slate = slate_payload("NBA", refresh=False)

    assert len(slate["schedule"]) == 1
    assert slate["schedule"][0]["game_time"].endswith("19:00:00-05:00")


def test_game_slate_matches_la_clippers_alias(monkeypatch):
    today = datetime.now(ZoneInfo("America/New_York")).date()
    monkeypatch.setattr(game_service, "latest_slate_predictions", lambda *_args, **_kwargs: [
        {"champion": {"away_team": "Charlotte Hornets", "home_team": "Los Angeles Clippers",
                      "game_start": f"{today.isoformat()}T19:00:00-05:00"}},
    ])
    monkeypatch.setattr(game_service, "fetch_game_times", lambda *_args: [
        {"away_team": "Charlotte Hornets", "home_team": "LA Clippers",
         "game_time": f"{today.isoformat()}T19:30:00-05:00"},
    ])

    assert slate_payload("NBA", refresh=False)["schedule"] == []


def test_game_slate_keeps_two_games_between_same_teams(monkeypatch):
    today = datetime.now(ZoneInfo("America/New_York")).date()
    monkeypatch.setattr(game_service, "latest_slate_predictions", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(game_service, "fetch_game_times", lambda *_args: [
        {"game": "BOS @ NYK", "game_time": f"{today.isoformat()}T13:00:00-05:00"},
        {"game": "BOS @ NYK", "game_time": f"{today.isoformat()}T19:00:00-05:00"},
    ])

    slate = slate_payload("NBA", refresh=False)

    assert len(slate["schedule"]) == 2


def test_prop_context_api_payload_is_shadow_only():
    context = prop_context_payload(GamePropContextPayload(
        sport="NFL",
        stat="Receiving Yards",
        team="DAL",
        expected_opportunities=8,
        game_prediction={
            "home_team": "DAL", "away_team": "PHI", "expected_margin": -8,
            "expected_total": 47, "blowout_probability": 0.2, "game_script": "away_leading",
        },
    ))
    assert context["shadow_only"] is True
    assert context["confidence_delta"] == 0.0


def test_games_pwa_surface_has_navigation_telemetry_and_mobile_styles():
    root = Path(__file__).resolve().parents[1]
    html = (root / "web/static/index.html").read_text()
    javascript = (root / "web/static/js/games.js").read_text()
    styles = (root / "web/static/styles.css").read_text()
    assert 'data-view-shortcut="games"' in html
    assert "game_prediction_to_prop" in javascript
    assert "game_context_influenced_prop" in (root / "web/static/app.js").read_text()
    assert "@media (max-width: 640px)" in styles
