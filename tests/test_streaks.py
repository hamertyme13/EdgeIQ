from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from repository.models.board_offer_observation_model import BoardOfferObservationModel as Board
from repository.models.provider_offer_snapshot_model import ProviderOfferSnapshotModel as Offer
from repository.models.streak_model import StreakModel
from web.application import streak_service as streaks
from web.routers.streaks import router

NOW = datetime(2026, 12, 14, 16, tzinfo=UTC)


def pick(i, when=None):
    return dict(platform="Underdog", player=f"Player {i}", sport="NBA", stat="Points",
                line=9.5, direction="Over", game=f"A{i}@B{i}",
                game_time=when.isoformat() if when else "", offer_snapshot_id=f"offer-{i}")


@pytest.fixture
def sessions(monkeypatch):
    engine = create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})
    StreakModel.__table__.create(engine)
    Board.__table__.create(engine)
    Offer.__table__.create(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(streaks, "SessionLocal", factory)
    yield factory
    engine.dispose()


def test_tracked_streak_uses_eleven_hits_and_never_estimates_payout(sessions):
    with sessions.begin() as session:
        row = streaks.new_streak(session, "tracked", [pick(1), pick(2)], NOW, wager=5)
        with pytest.raises(streaks.StreakError):
            streaks.record_cash_out(row, 15, NOW)
        for index in (0, 1):
            streaks.record_result(row, index, "Win", source="user reported")
        with pytest.raises(streaks.StreakError, match="next Eastern date"):
            streaks.append_picks(row, [pick(3)], NOW)
        for index in range(2, 11):
            at = NOW + timedelta(days=index - 1)
            streaks.append_picks(row, [pick(index + 1)], at)
            streaks.record_result(row, index, "Win", source="user reported")
            assert row.status == ("complete" if index == 10 else "ready")
        assert row.state["cash_out_amount"] is None
        streaks.record_cash_out(row, 4350, at)
        assert row.status == "cashed_out" and row.state["cash_out_amount"] == 4350


def test_auto_two_distinct_openers_continue_and_never_repeat_same_day(sessions, monkeypatch):
    monkeypatch.setattr(streaks, "_candidates", lambda _, now: [pick(i, now + timedelta(hours=1)) for i in range(1, 7)])
    assert streaks.run_paper_streaks(NOW) == {"created": 2, "advanced": 0, "waiting_for_offers": 0}
    assert streaks.run_paper_streaks(NOW)["created"] == 0
    with sessions.begin() as session:
        first, second = session.scalars(select(StreakModel).order_by(StreakModel.slot)).all()
        assert first.state["target"] == second.state["target"] == 10
        slots = [first, second]
        assert len({leg["player"] for row in slots for leg in row.state["legs"]}) == 4
        streaks.record_result(second, 0, "Loss", source="espn")
    monkeypatch.setattr(streaks.FinalStatsRepository, "find_result", lambda leg: {
        "actual": 12, "status": "played", "source": "espn", "game": "WRONG@GAME",
        "player": leg["player"], "game_date": streaks.eastern_day(NOW),
    })
    streaks.run_paper_streaks(NOW + timedelta(hours=5))
    assert streaks.list_streaks(NOW + timedelta(hours=5))[0]["status"] == "pending"
    monkeypatch.setattr(streaks.FinalStatsRepository, "find_result", lambda leg: {
        "actual": 12, "status": "played", "source": "espn", "game": leg["game"],
        "player": leg["player"], "game_date": streaks.eastern_day(NOW),
    })
    assert streaks.run_paper_streaks(NOW + timedelta(hours=5))["advanced"] == 0
    saved = streaks.list_streaks(NOW + timedelta(hours=5))
    assert saved[0]["hits"] == 2
    assert saved[0]["status"] == "ready"
    tomorrow = NOW + timedelta(days=1)
    monkeypatch.setattr(streaks, "_candidates", lambda _, now: [pick(i, now + timedelta(hours=1)) for i in range(7, 14)])
    assert streaks.run_paper_streaks(tomorrow) == {"created": 1, "advanced": 1, "waiting_for_offers": 0}
    assert streaks.run_paper_streaks(tomorrow)["advanced"] == 0


def test_paper_void_does_not_count_and_tenth_hit_completes(sessions):
    with sessions.begin() as session:
        row = streaks.new_streak(session, "paper", [pick(1), pick(2)], NOW)
        streaks.record_result(row, 0, "Win", source="user reported")
        streaks.record_result(row, 1, "Push", source="user reported")
        assert streaks.streak_payload(row, NOW)["hits"] == 1
        for index in range(2, 11):
            at = NOW + timedelta(days=index - 1)
            streaks.append_picks(row, [pick(index + 1)], at)
            streaks.record_result(row, index, "Win", source="user reported")
        assert streaks.streak_payload(row, at)["hits"] == 10
        assert row.status == "complete" and not streaks.streak_payload(row, at)["can_cash_out"]


def test_api_rejects_other_books_and_automatic_edits(sessions):
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    response = client.post("/api/streaks", json={"mode": "tracked", "wager": 5, "props": [pick(1), pick(2)]})
    assert response.status_code == 201
    streak_id = response.json()["id"]
    assert client.post(f"/api/streaks/{streak_id}/cash-out", json={"amount": 10}).status_code == 409
    assert client.post(f"/api/streaks/{streak_id}/result", json={"index": 0, "result": "Win"}).status_code == 200
    assert client.post(f"/api/streaks/{streak_id}/result", json={"index": 0, "result": "Loss"}).status_code == 409
    assert client.post("/api/streaks", json={"mode": "paper", "props": [pick(1) | {"platform": "PrizePicks"}]}).status_code == 422
    with sessions.begin() as session:
        auto = streaks.new_streak(session, "paper", [pick(1), pick(2)], NOW, slot=1)
        auto_id = auto.id
    assert client.post(f"/api/streaks/{auto_id}/result", json={"index": 0, "result": "Win"}).status_code == 409
    assert len(client.get("/api/streaks").json()["streaks"]) == 2


def test_import_records_historical_wins_and_an_optional_pending_pick(sessions, monkeypatch):
    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz)

    monkeypatch.setattr("web.routers.streaks.datetime", FixedDatetime)
    app = FastAPI()
    app.include_router(router)
    client = TestClient(app)
    url = "/api/streaks/import"
    opening_date = (NOW - timedelta(days=1)).date().isoformat()
    payload = {
        "opening_day": opening_date, "confirmed_opening_wins": True, "wager": 1,
        "props": [
            pick(1, NOW - timedelta(days=1)),
            pick(2, NOW - timedelta(days=1)),
            pick(3, NOW - timedelta(hours=1)),
        ],
    }
    assert client.post(url, json=payload | {"confirmed_opening_wins": False}).status_code == 422
    assert client.post(url, json=payload | {"opening_day": NOW.date().isoformat()}).status_code == 409
    invalid_third = payload["props"][:2] + [pick(3, NOW + timedelta(days=1))]
    assert client.post(url, json=payload | {"props": invalid_third}).status_code == 409
    assert client.get("/api/streaks").json()["streaks"] == []
    response = client.post(url, json=payload)
    assert response.status_code == 200
    row = response.json()
    assert row["wager"] == 1 and row["target"] == 11 and row["hits"] == 2
    assert row["status"] == "pending" and row["last_pick_day"] == NOW.date().isoformat()
    assert not row["can_cash_out"] and not row["can_advance"]
    assert [(leg["day"], leg["result"], leg["source"]) for leg in row["legs"]] == [
        (opening_date, "Win", "user reported"),
        (opening_date, "Win", "user reported"),
        (NOW.date().isoformat(), "Pending", ""),
    ]
    assert client.post(url, json=payload | {"props": [payload["props"][1], payload["props"][0], payload["props"][2]]}).json()["id"] == row["id"]
    assert client.post(url, json=payload | {"wager": 2}).status_code == 409
    assert len(client.get("/api/streaks").json()["streaks"]) == 1


def test_importing_just_two_wins_leaves_the_streak_ready(sessions):
    opening_day = (NOW - timedelta(days=1)).date()
    with sessions.begin() as session:
        row = streaks.import_tracked_openers(session, opening_day, [pick(1), pick(2)], 1, NOW)
        result = streaks.streak_payload(row, NOW)
        assert result["hits"] == 2 and result["status"] == "ready"
        assert result["can_advance"]


@pytest.mark.parametrize("provider,other", [("PrizePicks", "Underdog"), ("Underdog", "PrizePicks")])
def test_scheduler_uses_configured_fresh_offers_and_preserves_two_disjoint_openers(sessions, monkeypatch, provider, other):
    monkeypatch.setenv("EDGEIQ_PAPER_STREAK_PROVIDER", provider)
    with sessions.begin() as session:
        for i, (game, confidence, offer_type, expires, directions) in enumerate([
            ("BOS@NYK", 75, "standard", 1, '["Over"]'),
            ("IND@ATL", 74, "standard", 1, '["Over"]'),
            ("DEN@CHI", 70, "standard", 1, '["Over"]'),
            ("DEN@CHI", None, "standard", 1, '["Over"]'),
            ("DEN@CHI", 99, "discounted", 1, '["Over"]'),
            ("DEN@CHI", 99, "standard", -1, '["Over"]'),
            ("DEN@CHI", 99, "standard", 1, '["Under"]'),
            ("DEN@CHI", 100, "standard", 1, '["Over"]'),
        ]):
            start = (NOW + timedelta(hours=3)).isoformat()
            snapshot = f"board-{i}"
            book = other if i == 7 else provider
            session.add(Offer(
                snapshot_id=snapshot, provider=book, provider_event_id=game if i != 3 else "",
                provider_offer_id=f"ud-offer-{i}", provider_player_id=f"ud-player-{i}",
                player_key=f"player{i}", sport="NBA", stat="Points", line=9.5, game=game,
                allowed_directions=directions, offer_type=offer_type, game_start=start,
                last_observed_at=NOW.isoformat(), expires_at=(NOW + timedelta(minutes=expires)).isoformat(),
                created_at=NOW.isoformat(),
            ))
            session.add(Board(
                observation_key=snapshot, market_key=snapshot, offer_key=snapshot, offer_snapshot_id=snapshot,
                provider=book, normalized_player_key=f"player{i}", player=f"Player {i}",
                sport="NBA", stat="Points", direction="Over", line=9.5, game=game, scheduled_start=start,
                probability=confidence, eligibility_status="trackable",
            ))
    assert streaks.run_paper_streaks(NOW) == {"created": 2, "advanced": 0, "waiting_for_offers": 0}
    rows = streaks.list_streaks(NOW)
    assert {leg["offer_snapshot_id"] for row in rows for leg in row["legs"]} == {f"board-{i}" for i in range(4)}
    assert {leg["platform"] for row in rows for leg in row["legs"]} == {provider}
    assert all(len({leg["game"] for leg in row["legs"]}) == 2 for row in rows)
    assert not streaks.due_paper_entries(NOW + timedelta(hours=4))
    assert len(streaks.due_paper_entries(NOW + timedelta(hours=5))[0]["props"]) == 4
