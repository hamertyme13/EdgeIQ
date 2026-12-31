import json
import sys
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from analytics.simlab_nba_capture import (
    attach_box_score_usage,
    freeze_espn_final,
    freeze_offer,
    freeze_prizepicks_board,
    match_espn_identity,
)
from data.providers import espn
from repository.models.board_offer_observation_model import BoardOfferObservationModel
from repository.models.provider_offer_snapshot_model import ProviderOfferSnapshotModel
from scripts import capture_simlab_nba, match_simlab_nba, score_simlab_nba
from scripts.capture_simlab_nba import offer_query
from scripts.match_simlab_nba import match_batch
from scripts.score_simlab_nba import score_batch


def test_match_and_score_commands_preserve_research_artifacts(tmp_path, monkeypatch):
    def write(name, payload):
        path = tmp_path / name
        path.write_text(json.dumps(payload), encoding="utf-8")
        return str(path)

    def capture(records):
        return dict(schema_version=1, research_only=True, records=records)

    forecast = datetime(2026, 12, 4, tzinfo=UTC)
    start = forecast + timedelta(hours=1)
    offer = dict(kind="offer", source="PrizePicks", player_id="pp-player", snapshot_id="offer",
                 game="NYK @ BOS", market="points", game_start=start.isoformat(),
                 captured_at=forecast.isoformat(), line=20.5)
    offers = write("offers.json", capture([offer, offer | {"player_id": "unknown", "snapshot_id": "unresolved"}]))
    links = write("links.json", [dict(provider="PrizePicks", provider_player_id="pp-player", espn_player_id="7")])
    games = write("games.json", [dict(sport="NBA", source="espn", provider_event_id="8",
                                     game="NYK @ BOS", game_time=start.isoformat())])
    matched = tmp_path / "matched.json"
    monkeypatch.setattr(sys, "argv", ["match", "--offers", offers, "--player-links", links,
                                     "--schedule", games, "--output", str(matched)])
    match_simlab_nba.main()

    final = dict(kind="final", source="espn", player_id="7", game_id="8", market="points",
                 value=21, game_start=start.isoformat(),
                 available_at=(start + timedelta(hours=3)).isoformat())
    history = [final | dict(game_id=f"prior-{i}", game_start=(forecast - timedelta(days=i)).isoformat(),
                            available_at=(forecast - timedelta(hours=1)).isoformat()) for i in range(1, 6)]
    history_path = write("history.json", capture(history))
    result_path = write("final.json", capture([final]))
    output = tmp_path / "scores.json"
    monkeypatch.setattr(sys, "argv", ["score", "--offers", str(matched), "--finals", history_path,
                                     "--finals", result_path, "--output", str(output)])
    score_simlab_nba.main()
    original = output.read_bytes()
    report = json.loads(original)
    assert report["matched_offers"] == report["unresolved_offers"] == 1
    assert report["input_sha256"] == {
        "offers": sha256(matched.read_bytes()).hexdigest(),
        "finals": [sha256(Path(path).read_bytes()).hexdigest() for path in (history_path, result_path)],
    }
    assert {(row["model"], row["samples"]) for row in report["scores"]} == {("empirical", 1), ("poisson", 1)}
    result, = report["forecast_results"]
    assert (result["snapshot_id"], result["line"], result["actual"], result["outcome"],
            result["prior_games"]) == ("offer", 20.5, 21, "over", 5)
    assert result["probabilities"]["empirical"] == {"over": 1.0, "under": 0.0, "push": 0.0}
    with pytest.raises(SystemExit) as failure:
        score_simlab_nba.main()
    assert failure.value.code == 1
    assert output.read_bytes() == original


def test_live_schedule_uses_unique_eastern_slate_dates(monkeypatch):
    calls = []

    def fetch(sport, day):
        calls.append((sport, day.isoformat()))
        return [{"game": "NYK @ BOS"}]

    monkeypatch.setattr(match_simlab_nba, "fetch_game_times", fetch)
    offers = [{"kind": "offer", "game_start": start} for start in
              ("2026-12-03T23:30:00Z", "2026-12-04T01:00:00Z", "2026-12-04T23:30:00Z")]
    assert len(match_simlab_nba.fetch_batch_schedule(offers)) == 2
    assert calls == [("NBA", "2026-12-03"), ("NBA", "2026-12-04")]


def test_final_batch_uses_calendar_days_and_filters_nonfinal_rows(monkeypatch):
    now = datetime.now(UTC)
    end = now.date() - timedelta(days=1)
    calls = []

    def fetch(sport, day, *, record_diagnostics, only_event_id):
        assert sport == "NBA" and not record_diagnostics
        assert only_event_id is None
        calls.append(day)
        row = dict(sport=sport, stat="Points", actual=22, source="espn", status="played",
                   game_time=(now - timedelta(days=2)).isoformat(), provider_player_id="p",
                   provider_event_id=str(day))
        return [row, row | {"status": "live"}, row | {"stat": "Minutes", "actual": 28.5}]

    monkeypatch.setattr(capture_simlab_nba, "fetch_final_stats", fetch)
    records, total = capture_simlab_nba.capture_finals(end, 3)
    assert calls == [end - timedelta(days=i) for i in (2, 1, 0)]
    assert total == 9 and len(records) == 3
    assert all(row["minutes"] == 28.5 for row in records)
    assert all(datetime.fromisoformat(row["available_at"]) >= now for row in records)


def test_targeted_final_capture_does_not_fetch_other_or_unfinished_games(monkeypatch):
    day = datetime(2026, 12, 4).date()
    events = [{"id": event_id, "competitions": [{"status": {"type": {"completed": completed}}}]}
              for event_id, completed in (("8", True), ("9", False), ("10", True))]
    monkeypatch.setattr(espn, "_scoreboard", lambda *_: {"events": events})
    calls = []
    monkeypatch.setattr(espn, "_summary", lambda _, event_id, **kwargs: calls.append(event_id) or {})
    monkeypatch.setattr(espn, "_parse_summary", lambda *args, **kwargs: [{"stat": "Points"}])
    assert espn.fetch_final_stats("NBA", day, record_diagnostics=False, only_event_id="9") == []
    assert calls == []
    results = espn.fetch_final_stats("NBA", day, record_diagnostics=False, only_event_id="10")
    assert calls == ["10"]
    assert results[0]["provider_event_id"] == "10"


def test_cohort_finals_deduplicates_events_and_uses_eastern_dates(monkeypatch):
    calls = []

    def capture(day, days, *, event_id):
        calls.append((day.isoformat(), days, event_id))
        return [{"game_id": event_id}], 4

    monkeypatch.setattr(capture_simlab_nba, "capture_finals", capture)
    row = {"kind": "offer", "espn_game_id": "8", "game_start": "2020-12-06T03:00:00Z"}
    future = row | {"espn_game_id": "9", "game_start": "2999-12-06T03:00:00Z"}
    assert capture_simlab_nba.capture_cohort_finals([row, row, future]) == ([{"game_id": "8"}], 4)
    assert calls == [("2020-12-05", 1, "8")]


def test_score_frozen_cohort_requires_history_available_before_capture():
    now = datetime(2026, 12, 3, tzinfo=UTC)
    start = now + timedelta(hours=1)
    offer = dict(kind="offer", espn_player_id="p", espn_game_id="g", market="points",
                 captured_at=now.isoformat(), game_start=start.isoformat(), line=20.5)
    final = dict(kind="final", source="espn", player_id="p", market="points", value=21,
                 game_id="g", game_start=start.isoformat(),
                 available_at=(start + timedelta(hours=3)).isoformat())
    history = [
        final | dict(game_id=str(day), game_start=(now - timedelta(days=day)).isoformat(),
                     available_at=(now - timedelta(hours=1)).isoformat())
        for day in range(1, 6)
    ]
    batch = {"records": [offer], "unmatched_snapshot_ids": ["unresolved"]}
    report = score_batch(batch, [*history, final])
    assert report["game_progress"] == [{"game_id": "g", "offers": 1, "scored": 1, "has_final_evidence": True}]
    assert score_batch(batch, history)["game_progress"] == [
        {"game_id": "g", "offers": 1, "scored": 0, "has_final_evidence": False},
    ]
    assert {row["model"]: row["samples"] for row in report["scores"]} == {"empirical": 1, "poisson": 1}
    assert report["unresolved_offers"] == 1
    history[-1]["available_at"] = final["available_at"]
    assert score_batch(batch, [*history, final])["excluded"] == {"thin_prior_history": 1}


def test_pregame_discovery_filters_before_limiting():
    now = datetime(2026, 12, 3, tzinfo=UTC)
    model = ProviderOfferSnapshotModel
    engine = create_engine("sqlite://")
    model.__table__.create(engine)
    row = dict(provider="PrizePicks", provider_offer_id="o", provider_player_id="p",
               provider_event_id="g", player_key="player", sport="NBA", stat="Points", line=21.5,
               allowed_directions="[]", offer_type="standard", created_at=now.isoformat(),
               game_start=(now + timedelta(hours=1)).isoformat(),
               last_observed_at=(now - timedelta(seconds=1)).isoformat(),
               expires_at=(now + timedelta(minutes=5)).isoformat())
    with Session(engine) as session:
        session.add_all([
            model(**(row | {"snapshot_id": "fresh"})),
            model(**(row | {"snapshot_id": "expired", "expires_at": now.isoformat()})),
            model(**(row | {"snapshot_id": "started", "game_start": now.isoformat()})),
            model(**(row | {"snapshot_id": "unsupported", "stat": "Fantasy Score"})),
            model(**(row | {"snapshot_id": "missing-id", "provider_event_id": ""})),
        ])
        session.flush()
        results = session.execute(offer_query(now, offer_ids=None, limit=1)).mappings().all()
        session.add_all([
            model(**(row | {"snapshot_id": "alternate", "offer_type": "discounted",
                            "last_observed_at": now.isoformat()})),
            model(**(row | {"snapshot_id": "rebounds", "stat": "Rebounds"})),
            model(**(row | {"snapshot_id": "other-points", "provider_player_id": "other"})),
        ])
        diverse = session.execute(offer_query(now, offer_ids=None, limit=2, diverse=True)).mappings().all()
    assert [(record["snapshot_id"], record["player_key"])
            for result in results if (record := freeze_offer(result, now))] == [("fresh", "player")]
    assert [result["snapshot_id"] for result in diverse] == ["fresh", "rebounds"]


def test_mapping_requires_explicit_player_link_and_unique_exact_game():
    offer = {"source": "PrizePicks", "player_id": "pp", "game": "NYK @ BOS",
             "game_start": "2026-12-03T20:00:00-05:00"}
    links = [{"provider": "PrizePicks", "provider_player_id": "pp", "espn_player_id": "7"}]
    game = {"sport": "NBA", "source": "espn", "provider_event_id": "8", "game": "BOS vs NYK",
            "game_time": "2026-12-04T01:00:00Z"}
    assert match_espn_identity(offer, links, [game]) == {"espn_player_id": "7", "espn_game_id": "8"}
    assert match_espn_identity(offer, [], [game]) is None
    assert match_espn_identity(offer | {"game": "SAS @ DAL"}, links, [game | {"game": "SA@DAL"}]) == {
        "espn_player_id": "7", "espn_game_id": "8",
    }
    for provider_game, espn_game in (("MIL @ UTA", "MIL@UTAH"), ("WAS @ NYK", "WSH@NY")):
        assert match_espn_identity(offer | {"game": provider_game}, links, [game | {"game": espn_game}]) == {
            "espn_player_id": "7", "espn_game_id": "8",
        }
    assert match_espn_identity(offer, links, [game, game | {"provider_event_id": "9"}]) is None
    assert match_espn_identity(offer, links, [game | {"game_time": "2026-12-04T01:01:00Z"}]) is None
    frozen = offer | {"kind": "offer", "snapshot_id": "matched", "line": 21.5}
    other = frozen | {"snapshot_id": "unresolved", "player_id": "other"}
    batch = match_batch([frozen, other], links, [game])
    assert batch["records"] == [frozen | {"espn_player_id": "7", "espn_game_id": "8"}]
    assert batch["unmatched_snapshot_ids"] == ["unresolved"]
    assert batch["unmatched_reason_counts"] == {"missing_player_link": 1}
    review = match_batch([other, other | {"snapshot_id": "another", "source": "prizepicks",
                                         "player_key": "example player"}],
                         links, [game])["player_link_review"]
    assert review == [{"provider": "prizepicks", "provider_player_id": "other",
                       "reason": "missing_player_link", "snapshot_ids": ["another", "unresolved"],
                       "games": ["NYK @ BOS"], "player_keys": ["example player"]}]
    assert match_batch([frozen], links, [])["unmatched_reason_counts"] == {"no_exact_schedule_match": 1}
    assert not match_batch([frozen], links, [])["player_link_review"]
    conflicting_links = [links[0], links[0] | {"espn_player_id": "99"}]
    assert match_batch([frozen], conflicting_links, [game])["unmatched_reason_counts"] == {
        "ambiguous_player_link": 1,
    }
    assert "espn_player_id" not in frozen


def test_freeze_only_current_identified_pregame_offer():
    now = datetime(2026, 12, 3, tzinfo=UTC)
    row = {"sport": "NBA", "stat": "Points", "line": 21.5, "snapshot_id": "s",
           "provider": "PrizePicks", "provider_offer_id": "o", "provider_event_id": "g",
           "provider_player_id": "p", "game_start": (now + timedelta(hours=1)).isoformat(),
           "last_observed_at": now.isoformat(), "expires_at": (now + timedelta(minutes=5)).isoformat()}
    assert freeze_offer(row, now)["captured_at"] == now.isoformat()
    assert freeze_offer(row, now + timedelta(minutes=5)) is None
    assert freeze_offer(row | {"game_start": now.isoformat()}, now) is None


def test_live_board_capture_keeps_same_line_duplicates_but_not_conflicting_lines():
    now = datetime(2026, 12, 13, tzinfo=UTC)
    row = dict(league="NBA", status="pre_game", odds_type="standard", stale=False,
               team="SAC", game="NO @ SAC", stat="Points", line=20.5, player="Example",
               player_id="p", projection_id="o", provider_game_id="g",
               game_time=(now + timedelta(hours=2)).isoformat(),
               provider_offer_verified_at=(now - timedelta(minutes=1)).isoformat())
    duplicate = row | {"projection_id": "other", "adjusted_odds": True}
    ignored = [
        row | {"odds_type": "demon"}, row | {"is_promo": True}, row | {"stale": True},
        row | {"provider_offer_verified_at": ""}, row | {"team": "BOS"},
        row | {"provider_offer_verified_at": (now - timedelta(minutes=5)).isoformat()},
    ]
    record, = freeze_prizepicks_board([duplicate, *ignored, row], now)
    assert record["line"] == 20.5 and record["opponent"] == "NOP"
    assert record["offer_id"] == "o" and record["adjusted_odds"] is False
    assert not freeze_prizepicks_board([row, duplicate | {"line": 21.5}], now)
    assert not freeze_prizepicks_board([row], now + timedelta(hours=2))


def test_final_uses_capture_time_and_never_fabricates_missing_value():
    now = datetime(2026, 12, 3, tzinfo=UTC)
    row = {"sport": "NBA", "stat": "Assists", "actual": 0, "source": "espn", "status": "played",
           "game_time": (now - timedelta(hours=3)).isoformat(), "provider_player_id": "p",
           "provider_event_id": "g"}
    assert freeze_espn_final(row, now)["value"] == 0
    assert freeze_espn_final(row, now)["available_at"] == now.isoformat()
    assert freeze_espn_final(row | {"actual": None}, now) is None
    assert freeze_espn_final(row | {"status": "live"}, now) is None
    assert freeze_espn_final(row | {"game": "NY @ BOS", "team": "NYK"}, now)["opponent"] == "BOS"
    assert freeze_espn_final(row | {"game": "NO @ SAC", "team": "SAC"}, now)["opponent"] == "NOP"
    assert "opponent" not in freeze_espn_final(row | {"game": "NY @ BOS", "team": "PHI"}, now)


def test_pregame_opponent_uses_only_linked_unambiguous_board_evidence():
    now = datetime(2026, 12, 13, tzinfo=UTC)
    model = BoardOfferObservationModel
    engine = create_engine("sqlite://")
    model.__table__.create(engine)
    fields = dict(market_key="market", offer_key="offer", sport="NBA", stat="Points", line=20.5,
                  direction="Over", player="Example", normalized_player_key="example", provider="PrizePicks")
    records = [{"snapshot_id": key, "game": "NYK@BOS"} for key in ("linked", "conflicting", "missing")]
    with Session(engine) as session:
        for index, (snapshot, team, hours) in enumerate([
            ("linked", "NY", -1), ("linked", "BOS", 1),
            ("conflicting", "NYK", -2), ("conflicting", "BOS", -1), ("unrelated", "NYK", -1),
        ]):
            session.add(model(**fields, observation_key=str(index), offer_snapshot_id=snapshot, team=team,
                              captured_at=(now + timedelta(hours=hours)).replace(tzinfo=None)))
        session.flush()
        capture_simlab_nba.attach_pregame_opponents(session, records, now)
    assert [row.get("opponent") for row in records] == ["BOS", None, None]


def test_opportunity_requires_explicit_box_score_values():
    expected = {"field_goal_attempts": 14, "free_throw_attempts": 0, "turnovers": 3}
    labels = ["FG", "FT", "TO"]
    assert espn._nba_offensive_opportunity(labels, ["7-14", "0-0", "3"]) == expected
    assert espn._nba_offensive_opportunity(labels, ["7-2", "0-0", "3"]) is None
    assert espn._nba_offensive_opportunity(labels, ["7-14", "-", "3"]) is None
    assert espn._nba_offensive_opportunity(labels, ["7-14", "0-0"]) is None
    now = datetime(2026, 12, 8, tzinfo=UTC)
    row = dict(sport="NBA", source="espn", status="played", stat="Points", actual=22,
               provider_player_id="p", provider_event_id="g",
               game_time=(now - timedelta(hours=3)).isoformat())
    assert freeze_espn_final(row | {"offensive_opportunity": expected}, now)["offensive_opportunity"] == expected
    assert "offensive_opportunity" not in freeze_espn_final(
        row | {"offensive_opportunity": {"turnovers": 0}}, now,
    )


def test_usage_uses_official_team_totals_and_overtime():
    names = ["fieldGoalsMade-fieldGoalsAttempted", "freeThrowsMade-freeThrowsAttempted", "turnovers"]
    teams = [
        {"team": {"id": team}, "statistics": [
            {"name": name, "displayValue": value} for name, value in zip(names, values, strict=True)
        ]}
        for team, values in [("good", ["41-90", "17-20", "12"]), ("incomplete", ["40-90", "-", "10"])]
    ]
    summary = {"header": {"competitions": [{"status": {"period": 5}}]}, "boxscore": {"teams": teams}}
    totals = espn._nba_team_opportunity(summary)
    assert set(totals) == {"good"}
    assert totals["good"]["game_minutes"] == 53
    assert espn._nba_team_opportunity(summary, scoreboard_period=4) == {}
    without_period = {"boxscore": summary["boxscore"]}
    assert espn._nba_team_opportunity(without_period, scoreboard_period=5) == totals
    player = {"field_goal_attempts": 15, "free_throw_attempts": 5, "turnovers": 3}
    record = {"offensive_opportunity": player, "minutes": 32}
    attach_box_score_usage(record, totals["good"])
    assert record["box_score_usage_pct"] == pytest.approx(100 * 20.2 / 110.8 * 53 / 32, abs=0.0001)
    implausible = {"offensive_opportunity": player, "minutes": 1}
    attach_box_score_usage(implausible, totals["good"])
    assert "box_score_usage_pct" not in implausible
