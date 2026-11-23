import json
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import repository.database as database
from analytics.hierarchical_calibration import calibrate_probability
from analytics.nba_points_validation import evaluate_nba_points_predictions
from repository.database import Base
from repository.models.board_offer_observation_model import BoardOfferObservationModel
from repository.models.recommendation_snapshot_model import RecommendationSnapshotModel
from repository.models.shadow_prediction_model import ShadowPredictionModel
from repository.repositories import board_offer_repository as board_module
from repository.repositories import model_rehabilitation_repository as rehabilitation_module
from repository.repositories import settings_repository as settings_module
from repository.repositories.board_offer_repository import BoardOfferRepository
from repository.repositories.leg_recommendation_snapshot_repository import LegRecommendationSnapshotRepository
from repository.repositories.model_rehabilitation_repository import ModelRehabilitationRepository
from repository.repositories.provider_offer_snapshot_repository import ProviderOfferSnapshotRepository


def _isolated_database(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'rehabilitation.db'}")
    session_local = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "DATABASE_URL", f"sqlite:///{tmp_path / 'rehabilitation.db'}")
    monkeypatch.setattr(database, "SessionLocal", session_local)
    monkeypatch.setattr(rehabilitation_module, "SessionLocal", session_local)
    monkeypatch.setattr(settings_module, "SessionLocal", session_local)
    Base.metadata.create_all(engine)
    return session_local


def test_uncalibrated_probability_is_capped_below_extreme_confidence():
    result = calibrate_probability(0.98, sport="WNBA", stat="Points", provider="PrizePicks", direction="Over", projection_source="provider", rows=[])
    assert result["probability"] == 65.0
    assert result["paid_eligible"] is False


def test_shadow_ledger_uses_daily_cohorts_and_does_not_release_unsettled(tmp_path, monkeypatch):
    _isolated_database(tmp_path, monkeypatch)
    prop = {"player": "Player One", "sport": "WNBA", "stat": "Points", "line": 20.5, "direction": "Over", "platform": "PrizePicks", "game": "A @ B", "game_time": "2026-08-09T20:00:00Z", "confidence": 62}
    first = ModelRehabilitationRepository.queue_shadow([prop], model_version="shadow-test", target=1, cohort_date="2026-08-09")
    second = ModelRehabilitationRepository.queue_shadow([prop], model_version="shadow-test", target=1, cohort_date="2026-08-10")
    assert first["created"] == second["created"] == 1
    assert ModelRehabilitationRepository.shadow_status()["release_ready"] is False
    assert ModelRehabilitationRepository.shadow_status()["cohorts"] == 2


def test_shadow_queue_deduplicates_repeated_provider_markets(tmp_path, monkeypatch):
    _isolated_database(tmp_path, monkeypatch)
    prop = {"player": "Player One", "sport": "WNBA", "stat": "Points", "line": 20.5, "direction": "Over", "platform": "PrizePicks", "game": "A @ B", "game_time": "2026-08-09T20:00:00Z", "confidence": 62}
    first = ModelRehabilitationRepository.queue_shadow(
        [prop, dict(prop)], model_version="shadow-test", target=None, cohort_date="2026-08-09"
    )
    second = ModelRehabilitationRepository.queue_shadow(
        [prop], model_version="shadow-test", target=None, cohort_date="2026-08-09"
    )
    assert first["created"] == 1
    assert first["queued"] == 1
    assert second["created"] == 0
    assert second["queued"] == 1


def test_shadow_queue_uses_explicit_utc_lock_time_not_database_wall_clock(tmp_path, monkeypatch):
    sessions = _isolated_database(tmp_path, monkeypatch)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2030, 1, 2, 3, 4, 5, 123456, tzinfo=tz)

    monkeypatch.setattr(rehabilitation_module, "datetime", FixedDateTime)
    ModelRehabilitationRepository.queue_shadow([{
        "player": "Clock Player", "sport": "NBA", "stat": "Points", "line": 20.5,
        "direction": "Over", "platform": "PrizePicks", "game": "BOS @ NYK",
        "game_time": "2030-01-02T23:00:00Z", "probability": 60,
    }], model_version="nba-points-board/clock-test", target=None, cohort_date="2030-01-02")

    with sessions() as session:
        row = session.query(ShadowPredictionModel).one()
        assert row.predicted_at == datetime(2030, 1, 2, 3, 4, 5, 123456)


def test_shadow_queue_respects_full_cohort_target(tmp_path, monkeypatch):
    _isolated_database(tmp_path, monkeypatch)
    props = [
        {"player": f"Player {index}", "sport": "WNBA", "stat": "Points", "line": 20.5,
         "direction": "Over", "platform": "PrizePicks", "game": "A @ B",
         "game_time": "2026-08-09T20:00:00Z", "confidence": 62}
        for index in range(3)
    ]
    first = ModelRehabilitationRepository.queue_shadow(
        props, model_version="shadow-test", target=2, cohort_date="2026-08-09"
    )
    second = ModelRehabilitationRepository.queue_shadow(
        props, model_version="shadow-test", target=2, cohort_date="2026-08-09"
    )
    assert first["created"] == 2
    assert second["created"] == 0
    assert second["queued"] == 2


def test_nba_points_board_reader_keeps_locked_forecast_and_outcome(tmp_path, monkeypatch):
    sessions = _isolated_database(tmp_path, monkeypatch)
    snapshot = {
        "source": "verified_history_distribution",
        "feature_as_of": "2026-10-24T11:00:00Z",
        "features": {"season_end": "2026-10-23", "verified_games": 10},
    }
    ModelRehabilitationRepository.queue_shadow([{
        "player": "NBA Player", "sport": "NBA", "stat": "Points", "line": 20.5,
        "direction": "Over", "platform": "PrizePicks", "game": "BOS @ NYK",
        "game_time": "2026-10-24T23:00:00Z", "projection": 22,
        "probability": 60, "forecast_snapshot": snapshot,
    }], model_version="nba-points-board/champion-v1", target=None, cohort_date="2026-10-24")
    with sessions() as session:
        row = session.query(ShadowPredictionModel).one()
        row.status = "Win"
        row.actual = 24
        row.outcome_source = "espn"
        row.predicted_at = datetime(2026, 10, 24, 12, tzinfo=UTC)
        row.settled_at = datetime(2026, 10, 25, 2, tzinfo=UTC)
        session.commit()

    evidence = ModelRehabilitationRepository.nba_points_board_validation_rows()

    assert len(evidence) == 1
    assert evidence[0]["feature_snapshot"] == snapshot
    assert evidence[0]["feature_as_of"] == snapshot["feature_as_of"]
    assert evidence[0]["team"] == ""
    assert evidence[0]["evidence_origin"] == "prospective_board"
    report = evaluate_nba_points_predictions(evidence)
    assert report["eligible_independent"] == 1
    assert report["evidence_origins"] == {"prospective_board": 1}


def test_recommendation_snapshots_are_immutable(tmp_path, monkeypatch):
    _isolated_database(tmp_path, monkeypatch)
    first = ModelRehabilitationRepository.save_feed({"feed": {"platform": "PrizePicks"}, "props": [{"line": 10.5}]})
    second = ModelRehabilitationRepository.save_feed({"feed": {"platform": "Underdog"}, "props": [{"line": 11.5}]})
    history = ModelRehabilitationRepository.snapshot_history()
    assert first["snapshot_id"] != second["snapshot_id"]
    assert len(history) == 2


def test_new_snapshots_are_compressed_and_legacy_json_remains_readable(tmp_path, monkeypatch):
    sessions = _isolated_database(tmp_path, monkeypatch)
    saved = ModelRehabilitationRepository.save_feed({"feed": {"platform": "PrizePicks"}})
    with sessions() as session:
        row = session.query(RecommendationSnapshotModel).filter_by(snapshot_id=saved["snapshot_id"]).one()
        assert row.payload.startswith("zlib64:")
        row.payload = json.dumps(saved)
        session.commit()
    assert ModelRehabilitationRepository.get_snapshot(saved["snapshot_id"])["snapshot_id"] == saved["snapshot_id"]


def test_feed_settings_store_only_snapshot_pointer_and_load_legacy_payload(tmp_path, monkeypatch):
    _isolated_database(tmp_path, monkeypatch)
    saved = ModelRehabilitationRepository.save_feed({"feed": {"platform": "PrizePicks"}})
    assert settings_module.SettingsRepository.get(ModelRehabilitationRepository.FEED_KEY) == saved["snapshot_id"]
    assert ModelRehabilitationRepository.load_feed()["snapshot_id"] == saved["snapshot_id"]

    settings_module.SettingsRepository.set(
        ModelRehabilitationRepository.FEED_KEY, '{"snapshot_id":"legacy","feed":{"platform":"Underdog"}}',
    )
    assert ModelRehabilitationRepository.load_feed()["feed"]["platform"] == "Underdog"


def test_daily_snapshot_pointers_survive_switching_provider_and_sport(tmp_path, monkeypatch):
    _isolated_database(tmp_path, monkeypatch)
    first = ModelRehabilitationRepository.save_feed({"daily_briefing": {
        "platform": "PrizePicks", "requested_platform": "Both", "sport": "WNBA", "top_opportunities": [],
    }})
    second = ModelRehabilitationRepository.save_feed({"daily_briefing": {
        "platform": "Underdog", "sport": "NFL", "top_opportunities": [],
    }})
    assert ModelRehabilitationRepository.load_daily_feed("PrizePicks", "WNBA")["snapshot_id"] == first["snapshot_id"]
    assert ModelRehabilitationRepository.load_daily_feed("Both", "WNBA")["snapshot_id"] == first["snapshot_id"]
    assert ModelRehabilitationRepository.load_daily_feed("Underdog", "NFL")["snapshot_id"] == second["snapshot_id"]
    assert ModelRehabilitationRepository.load_daily_feed("prizepicks", "wnba")["snapshot_id"] == first["snapshot_id"]


def test_actionable_rows_receive_the_persisted_snapshot_identity(tmp_path, monkeypatch):
    _isolated_database(tmp_path, monkeypatch)
    saved = ModelRehabilitationRepository.save_feed({
        "feed": {"platform": "PrizePicks", "purpose": "Shared actionable recommendation feed."},
        "opportunity_feed": {"opportunities": [{"player": "Player One"}]},
    }, model_version="edgeiq-test")
    history = ModelRehabilitationRepository.snapshot_history(1)[0]
    opportunity = history["payload"]["opportunity_feed"]["opportunities"][0]
    assert opportunity["recommendation_snapshot_id"] == saved["snapshot_id"]
    assert opportunity["model_version"] == "edgeiq-test"


def test_scored_feed_leg_links_immutable_offer_and_model_evidence(tmp_path, monkeypatch):
    _isolated_database(tmp_path, monkeypatch)
    saved = ModelRehabilitationRepository.save_feed({
        "props": [{
            "player": "Player One", "sport": "WNBA", "stat": "Points",
            "line": 18.5, "direction": "Over", "platform": "PrizePicks",
            "game": "A @ B", "game_time": "2026-10-01T20:00:00Z",
            "provider_offer_id": "offer-1", "projection": 21.0,
            "confidence": 61.0, "feature_as_of": "2026-09-28T12:00:00Z",
        }],
    }, model_version="edgeiq-test")
    prop = saved["props"][0]
    assert prop["offer_snapshot_id"]
    evidence = LegRecommendationSnapshotRepository.get(prop["leg_recommendation_snapshot_id"])
    assert evidence["feed_snapshot_id"] == saved["snapshot_id"]
    assert evidence["offer_snapshot_id"] == prop["offer_snapshot_id"]
    assert evidence["projection"] == 21.0
    assert ModelRehabilitationRepository.get_snapshot(saved["snapshot_id"])["props"][0]["leg_recommendation_snapshot_id"] == prop["leg_recommendation_snapshot_id"]


def test_settled_board_result_joins_to_immutable_leg_evidence(tmp_path, monkeypatch):
    session_local = _isolated_database(tmp_path, monkeypatch)
    monkeypatch.setattr(board_module, "SessionLocal", session_local)
    game = (datetime.now(UTC) + timedelta(days=2)).replace(hour=20, minute=0, second=0, microsecond=0)
    feature_time = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    saved = ModelRehabilitationRepository.save_feed({"props": [{
        "player": "Player One", "sport": "WNBA", "stat": "Points",
        "line": 18.5, "direction": "Over", "platform": "PrizePicks",
        "game": "A @ B", "game_time": game.isoformat(), "provider_offer_id": "offer-1",
        "projection": 21.0, "confidence": 61.0, "feature_as_of": feature_time,
    }]}, model_version="edgeiq-test")
    BoardOfferRepository.record_many(saved["props"], "PrizePicks")
    monkeypatch.setattr(board_module.FinalStatsRepository, "find_result", lambda prop: {
        "actual": 22.0, "status": "played", "source": "espn",
        "game_date": game.date().isoformat(),
    })
    assert BoardOfferRepository.settle_pending(now=game + timedelta(hours=5))["settled"] == 1
    linked = LegRecommendationSnapshotRepository.settled_linked_rows()
    assert linked["settled_board_offers"] == 1
    assert linked["linkage"] == {
        "recommendation_snapshots": 1, "with_board_offer": 1, "with_settled_board_offer": 1,
    }
    assert linked["rows"][0]["snapshot_id"] == saved["props"][0]["leg_recommendation_snapshot_id"]
    assert linked["rows"][0]["actual"] == 22.0


def test_large_board_defers_coverage_count_but_keeps_linked_outcome(tmp_path, monkeypatch):
    session_local = _isolated_database(tmp_path, monkeypatch)
    monkeypatch.setattr(board_module, "SessionLocal", session_local)
    game = (datetime.now(UTC) + timedelta(days=2)).replace(hour=20, minute=0, second=0, microsecond=0)
    saved = ModelRehabilitationRepository.save_feed({"props": [{
        "player": "Player One", "sport": "WNBA", "stat": "Points",
        "line": 18.5, "direction": "Over", "platform": "PrizePicks",
        "game": "A @ B", "game_time": game.isoformat(), "provider_offer_id": "offer-1",
        "projection": 21.0, "confidence": 61.0,
    }]}, model_version="edgeiq-test")
    BoardOfferRepository.record_many(saved["props"], "PrizePicks")
    monkeypatch.setattr(board_module.FinalStatsRepository, "find_result", lambda prop: {
        "actual": 22.0, "status": "played", "source": "espn",
        "game_date": game.date().isoformat(),
    })
    assert BoardOfferRepository.settle_pending(now=game + timedelta(hours=5))["settled"] == 1
    with session_local() as session:
        observation = session.query(BoardOfferObservationModel).one()
        observation.id = 100_001
        session.commit()

    linked = LegRecommendationSnapshotRepository.settled_linked_rows()
    assert linked["settled_board_offers"] is None
    assert linked["board_coverage_status"] == "deferred_large_board"
    assert linked["rows"][0]["actual"] == 22.0


def test_verified_today_candidate_links_to_settled_provider_board(tmp_path, monkeypatch):
    from web import app as web_app

    session_local = _isolated_database(tmp_path, monkeypatch)
    monkeypatch.setattr(board_module, "SessionLocal", session_local)
    monkeypatch.setattr(web_app, "_end_to_end_prop_eligibility", lambda raw: {"eligible": True, "provider": "ESPN"})
    monkeypatch.setattr(web_app, "_line_sanity_flags", lambda payload: [])
    game = (datetime.now(UTC) + timedelta(days=2)).replace(hour=20, minute=0, second=0, microsecond=0)
    raw = {
        "player": "Player One", "sport": "WNBA", "stat": "Points", "line": 18.5,
        "direction": "Over", "platform": "PrizePicks", "game": "A @ B",
        "game_time": game.isoformat(), "provider_offer_id": "offer-123",
        "provider_player_id": "player-456", "provider_event_id": "event-789",
        "standard_line": 18.5, "baseline_line": 18.5,
        "end_to_end_confirmed": True,
    }
    analyzed = {**raw, "projection": 21.0, "confidence": 61.0}
    candidate = web_app._confirmed_prop_candidate(raw, analyzed)
    assert candidate is not None
    candidate.pop("_raw")
    saved = ModelRehabilitationRepository.save_feed({
        "daily_briefing": {"platform": "PrizePicks", "top_opportunities": [candidate]},
    }, model_version="edgeiq-test")
    board_rows = ProviderOfferSnapshotRepository.capture_many([raw])
    assert saved["daily_briefing"]["top_opportunities"][0]["offer_snapshot_id"] == board_rows[0]["offer_snapshot_id"]
    assert BoardOfferRepository.record_many(board_rows, "PrizePicks") == 1
    monkeypatch.setattr(board_module.FinalStatsRepository, "find_result", lambda prop: {
        "actual": 22.0, "status": "played", "source": "espn",
        "game_date": game.date().isoformat(),
    })
    assert BoardOfferRepository.settle_pending(now=game + timedelta(hours=5))["settled"] == 1
    linked = LegRecommendationSnapshotRepository.settled_linked_rows()
    assert len(linked["rows"]) == 1
    assert linked["linkage"]["with_settled_board_offer"] == 1
    assert linked["rows"][0]["actual"] == 22.0


def test_feed_freezes_exact_no_vig_market_baseline(tmp_path, monkeypatch):
    _isolated_database(tmp_path, monkeypatch)
    now = datetime.now(UTC)
    game = now + timedelta(days=2)
    saved = ModelRehabilitationRepository.save_feed({"props": [{
        "player": "Player One", "sport": "WNBA", "stat": "Points",
        "line": 18.5, "direction": "Over", "platform": "PrizePicks",
        "game": "A @ B", "game_time": game.isoformat(), "provider_offer_id": "offer-1",
        "projection": 21.0, "confidence": 61.0,
        "decision_receipt": {"market_consensus": {
            "available": True, "source_type": "multi_book_no_vig", "stale": False,
            "book_count": 3, "timestamped_book_count": 3,
            "market_probability": 54.0, "line": 18.5,
            "direction": "Over", "oldest_update": (now - timedelta(minutes=5)).isoformat(),
            "last_update": (now - timedelta(minutes=3)).isoformat(),
            "event": {"event_id": "event-1", "commence_time": game.isoformat()},
        }},
    }]}, model_version="edgeiq-test")
    evidence = LegRecommendationSnapshotRepository.get(saved["props"][0]["leg_recommendation_snapshot_id"])
    assert evidence["market_baseline"]["probability"] == 54.0
    assert evidence["market_baseline_exclusion"] == ""


def test_new_feed_keeps_retained_section_identity_and_locks_scores(tmp_path, monkeypatch):
    from copy import deepcopy

    _isolated_database(tmp_path, monkeypatch)
    original = {
        "feed": {"platform": "PrizePicks", "sport": "WNBA"},
        "daily_briefing": {"top_opportunities": [{
            "player": "Player", "stat": "Points", "line": 18.5, "confidence": 60,
        }]},
    }
    before = deepcopy(original)
    first = ModelRehabilitationRepository.save_feed(original, model_version="score-test")
    assert original == before
    saved_prop = first["daily_briefing"]["top_opportunities"][0]
    assert saved_prop["edgeiq_score"]["snapshot_id"] == first["snapshot_id"]
    second = ModelRehabilitationRepository.save_feed({
        "feed": {"platform": "Underdog", "sport": "NFL"},
        "opportunity_feed": {"opportunities": [{"player": "Another", "stat": "Passing Yards", "line": 200}]},
    })
    retained = second["daily_briefing"]["top_opportunities"][0]
    assert retained == saved_prop
    assert second["daily_briefing"]["recommendation_snapshot_id"] == first["snapshot_id"]
    assert second["opportunity_feed"]["recommendation_snapshot_id"] == second["snapshot_id"]
    history = ModelRehabilitationRepository.snapshot_history(2)
    assert history[0]["platform"] == "Underdog"
    assert history[0]["sport"] == "NFL"
    assert history[1]["payload"]["daily_briefing"]["top_opportunities"][0] == saved_prop


def test_snapshot_automatically_queues_complete_props_for_shadow_evidence(tmp_path, monkeypatch):
    _isolated_database(tmp_path, monkeypatch)
    saved = ModelRehabilitationRepository.save_feed({
        "feed": {"platform": "PrizePicks", "purpose": "recommendation_feed"},
        "props": [{
            "player": "College QB", "team": "AAA", "sport": "NCAAF",
            "stat": "Passing Yards", "line": 275.5, "direction": "Over",
            "platform": "PrizePicks", "game": "AAA @ BBB",
            "game_time": "2026-08-30T20:00:00Z", "confidence": 58,
        }],
    }, model_version="edgeiq-test")

    assert saved["evidence_capture"]["eligible_props"] == 1
    assert saved["evidence_capture"]["created"] == 1
    assert ModelRehabilitationRepository.shadow_rows()[0]["sport"] == "NCAAF"

    second = ModelRehabilitationRepository.save_feed({
        "props": [{
            "player": "College Receiver", "team": "BBB", "sport": "NCAAF",
            "stat": "Receiving Yards", "line": 72.5, "direction": "Over",
            "platform": "PrizePicks", "game": "AAA @ BBB",
            "game_time": "2026-08-30T20:00:00Z", "confidence": 57,
        }],
    }, model_version="edgeiq-test")
    assert second["evidence_capture"]["created"] == 1
    assert len(ModelRehabilitationRepository.shadow_rows()) == 2


def test_shadow_settlement_uses_verified_result_evidence(tmp_path, monkeypatch):
    _isolated_database(tmp_path, monkeypatch)
    ModelRehabilitationRepository._legacy_migrated = True
    ModelRehabilitationRepository.queue_shadow([{
        "player": "Player One", "sport": "WNBA", "stat": "Points", "line": 20.5,
        "direction": "Over", "platform": "PrizePicks", "game": "A @ B",
        "game_time": "2026-08-08T20:00:00Z", "confidence": 62,
    }], model_version="shadow-test", target=1, cohort_date="2026-08-08")
    monkeypatch.setattr(
        "repository.repositories.model_rehabilitation_repository.FinalStatsRepository.find_result",
        lambda _prop: {"actual": 24.0, "status": "played", "source": "ESPN public"},
    )
    result = ModelRehabilitationRepository.settle_pending()
    assert result["settled"] == 1
    assert ModelRehabilitationRepository.shadow_rows()[0]["result"] == "Win"


def test_nba_board_settlement_is_not_starved_by_older_shadow_rows(tmp_path, monkeypatch):
    sessions = _isolated_database(tmp_path, monkeypatch)
    ModelRehabilitationRepository._legacy_migrated = True
    old = {"player": "Older Player", "sport": "WNBA", "stat": "Points", "line": 20.5,
           "direction": "Over", "platform": "PrizePicks", "game": "A @ B",
           "game_time": "2026-08-08T20:00:00Z"}
    nba = {"player": "NBA Player", "sport": "NBA", "stat": "Points", "line": 20.5,
           "direction": "Over", "platform": "PrizePicks", "game": "BOS @ NYK",
           "game_time": "2026-10-08T20:00:00Z"}
    ModelRehabilitationRepository.queue_shadow([old], model_version="old-shadow", target=None)
    ModelRehabilitationRepository.queue_shadow([nba], model_version="nba-points-board/champion", target=None)
    monkeypatch.setattr(
        "repository.repositories.model_rehabilitation_repository.FinalStatsRepository.find_result",
        lambda prop: {"actual": 24.0, "status": "played", "source": "ESPN public"}
        if prop["sport"] == "NBA" else None,
    )

    result = ModelRehabilitationRepository.settle_pending(limit=1, model_version_prefix="nba-points-board/")

    assert result["settled"] == 1
    with sessions() as session:
        rows = {row.model_version: row for row in session.query(ShadowPredictionModel).all()}
        assert rows["old-shadow"].status == "shadow_pending"
        assert rows["old-shadow"].settlement_attempts == 0
        assert rows["nba-points-board/champion"].status == "Win"
    assert ModelRehabilitationRepository.settle_pending(limit=1, model_version_prefix="nba-points-board/")["settled"] == 0


def test_nba_board_settlement_rotates_past_unresolved_older_games(tmp_path, monkeypatch):
    sessions = _isolated_database(tmp_path, monkeypatch)
    ModelRehabilitationRepository._legacy_migrated = True
    older = {"player": "Unmatched Player", "sport": "NBA", "stat": "Points", "line": 20.5,
             "direction": "Over", "platform": "PrizePicks", "game": "AAA @ BBB",
             "game_time": "2026-10-08T20:00:00Z"}
    newer = {"player": "Verified Player", "sport": "NBA", "stat": "Points", "line": 20.5,
             "direction": "Over", "platform": "PrizePicks", "game": "CCC @ DDD",
             "game_time": "2026-10-09T20:00:00Z"}
    ModelRehabilitationRepository.queue_shadow([older, newer], model_version="nba-points-board/test", target=None)
    monkeypatch.setattr(
        "repository.repositories.model_rehabilitation_repository.FinalStatsRepository.find_result",
        lambda prop: {"actual": 24.0, "status": "played", "source": "ESPN public"}
        if prop["player"] == "Verified Player" else None,
    )

    first = ModelRehabilitationRepository.settle_pending(limit=1, model_version_prefix="nba-points-board/")
    second = ModelRehabilitationRepository.settle_pending(limit=1, model_version_prefix="nba-points-board/")

    assert first["pending"] == 1
    assert second["settled"] == 1
    with sessions() as session:
        rows = {row.player: row for row in session.query(ShadowPredictionModel).all()}
        assert rows["Unmatched Player"].status == "shadow_pending"
        assert rows["Unmatched Player"].last_attempt_at is not None
        assert rows["Verified Player"].status == "Win"


def test_workload_shadow_waits_for_exact_final_and_only_settles_once(tmp_path, monkeypatch):
    sessions = _isolated_database(tmp_path, monkeypatch)
    base = {"player": "Runner", "sport": "NCAAF", "stat": "Rushing Yards", "line": 50.5,
            "direction": "Over", "platform": "PrizePicks", "game": "A @ B",
            "game_time": "2026-10-08T20:00:00Z"}
    prefix = "workload-stat-board/ncaaf/"
    ModelRehabilitationRepository.queue_shadow([base], model_version=prefix + "test", target=None)
    final = {"actual": 54, "status": "played", "source": "espn", "player": "Runner",
             "game": "A @ C", "game_date": "2026-10-08"}
    monkeypatch.setattr(rehabilitation_module.FinalStatsRepository, "find_result", lambda _prop: final)
    assert ModelRehabilitationRepository.settle_pending(model_version_prefix=prefix)["pending"] == 1
    final["game"] = "A @ B"
    assert ModelRehabilitationRepository.settle_pending(model_version_prefix=prefix)["settled"] == 1
    assert ModelRehabilitationRepository.settle_pending(model_version_prefix=prefix)["attempted"] == 0
    with sessions() as session:
        row = session.query(ShadowPredictionModel).one()
        assert (row.status, row.actual, row.settlement_attempts) == ("Win", 54, 2)


def test_nba_board_settlement_skips_future_games_without_using_batch(tmp_path, monkeypatch):
    sessions = _isolated_database(tmp_path, monkeypatch)
    ModelRehabilitationRepository._legacy_migrated = True
    future = {"player": "Future Player", "sport": "NBA", "stat": "Points", "line": 20.5,
              "direction": "Over", "platform": "PrizePicks", "game": "BOS @ NYK",
              "game_time": "2030-10-08T20:00:00Z"}
    due = {**future, "player": "Due Player", "game_time": "2026-10-08T20:00:00Z"}
    ModelRehabilitationRepository.queue_shadow(
        [future, due], model_version="nba-points-board/test", target=None,
    )
    with sessions() as session:
        row = session.query(ShadowPredictionModel).filter_by(player="Future Player").one()
        row.last_attempt_at = None
        session.query(ShadowPredictionModel).filter_by(player="Due Player").one().last_attempt_at = datetime(2026, 10, 8)
        session.commit()
    seen = []

    def final_for(prop):
        seen.append(prop["player"])
        return {"actual": 24.0, "status": "played", "source": "espn"}

    monkeypatch.setattr(rehabilitation_module.FinalStatsRepository, "find_result", final_for)
    result = ModelRehabilitationRepository.settle_pending(limit=1, model_version_prefix="nba-points-board/")

    assert result["settled"] == result["attempted"] == result["deferred_future"] == 1
    assert seen == ["Due Player"]
    with sessions() as session:
        future_row = session.query(ShadowPredictionModel).filter_by(player="Future Player").one()
        assert future_row.last_attempt_at is None
        assert future_row.settlement_attempts == 0


def test_nba_board_settlement_excludes_legacy_combo_without_final_lookup(tmp_path, monkeypatch):
    sessions = _isolated_database(tmp_path, monkeypatch)
    ModelRehabilitationRepository._legacy_migrated = True
    ModelRehabilitationRepository.queue_shadow([{
        "player": "Player One + Player Two", "team": "BOS/NYK", "sport": "NBA",
        "stat": "Points", "line": 40.5, "direction": "Over", "platform": "PrizePicks",
        "game": "BOS @ NYK", "game_time": "2026-10-08T20:00:00Z",
    }], model_version="nba-points-board/test", target=None)
    monkeypatch.setattr(
        "repository.repositories.model_rehabilitation_repository.FinalStatsRepository.find_result",
        lambda _prop: pytest.fail("Legacy combo must not be sent to individual final-stat lookup"),
    )

    result = ModelRehabilitationRepository.settle_pending(limit=1, model_version_prefix="nba-points-board/")

    assert result["excluded"] == result["attempted"] == 1
    assert result["settled"] == 0
    with sessions() as session:
        row = session.query(ShadowPredictionModel).one()
        assert row.status == "shadow_excluded"
        assert "Not an individual NBA Points offer" in row.last_settlement_error
    assert ModelRehabilitationRepository.settle_pending(
        limit=1, model_version_prefix="nba-points-board/"
    )["attempted"] == 0


def test_nba_board_capture_cursor_is_scoped_to_day_and_model_family(tmp_path, monkeypatch):
    sessions = _isolated_database(tmp_path, monkeypatch)
    row = {
        "player": "First Player", "team": "BOS", "sport": "NBA", "stat": "Points",
        "line": 20.5, "direction": "Over", "platform": "PrizePicks",
        "game": "BOS @ NYK", "game_time": "2026-10-24T23:00:00Z",
        "forecast_snapshot": {"source": "verified_history_distribution", "feature_as_of": "2026-10-24T12:00:00Z", "features": {
            "nba_points_history_provenance": {"status": "verified"},
            "nba_points_minutes_shadow": {"status": "awaiting_holdout"},
        }},
    }
    ModelRehabilitationRepository.queue_shadow(
        [row], model_version="nba-points-board/champion-v1", target=None,
        cohort_date="2026-10-24",
    )
    ModelRehabilitationRepository.queue_shadow(
        [{**row, "player": "Other Player"}], model_version="unrelated-shadow", target=None,
        cohort_date="2026-10-24",
    )
    with sessions() as session:
        locked = session.query(ShadowPredictionModel).filter(
            ShadowPredictionModel.model_version.like("nba-points-board/%")
        ).one()
        locked.predicted_at = datetime(2026, 10, 24, 13, tzinfo=UTC).replace(tzinfo=None)
        session.commit()
    assert ModelRehabilitationRepository.nba_points_board_captured_player_games("2026-10-24") == {
        ("firstplayer", "2026-10-24T23:00:00Z"),
    }
    assert ModelRehabilitationRepository.nba_points_board_captured_player_games("2026-10-25") == set()
    assert ModelRehabilitationRepository.nba_points_board_cohort_summary("2026-10-24") == {
        "captured_total": 1,
        "qualified_forecasts_total": 1,
        "pregame_verified_locks_total": 1,
        "qualified_pregame_locks_total": 1,
        "lock_statuses_total": {"pregame_locked": 1},
        "forecast_sources_total": {"verified_history_distribution": 1},
        "challenger_statuses_total": {
            "minutes": {"awaiting_holdout": 1}, "shot_volume": {"not_recorded": 1},
        },
        "market_prior_verified_game_counts_total": {},
    }


def test_nba_board_pregame_lock_does_not_qualify_market_prior(tmp_path, monkeypatch):
    sessions = _isolated_database(tmp_path, monkeypatch)
    ModelRehabilitationRepository.queue_shadow([{
        "player": "New Player", "team": "BOS", "sport": "NBA", "stat": "Points",
        "line": 20.5, "direction": "Over", "platform": "PrizePicks",
        "game": "BOS @ NYK", "game_time": "2026-10-24T23:00:00Z",
        "forecast_snapshot": {
            "source": "market_prior", "feature_as_of": "2026-10-24T12:00:00Z",
            "features": {"verified_games": 3, "nba_points_history_provenance": {"status": "verified"}},
        },
    }], model_version="nba-points-board/market-v1", target=None, cohort_date="2026-10-24")
    with sessions() as session:
        row = session.query(ShadowPredictionModel).one()
        row.predicted_at = datetime(2026, 10, 24, 13)
        session.commit()
    summary = ModelRehabilitationRepository.nba_points_board_cohort_summary("2026-10-24")
    assert summary["pregame_verified_locks_total"] == 1
    assert summary["qualified_pregame_locks_total"] == 0
    assert summary["market_prior_verified_game_counts_total"] == {3: 1}
