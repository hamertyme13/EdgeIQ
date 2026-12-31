from analytics.nba_points_minutes import MODEL_VERSION as MINUTES_SHADOW_VERSION
from models.entry import Entry
from models.platform import Platform
from models.player import Player
from models.prop import Prop
from models.stat_type import StatType
from repository.repositories.entry_repository import EntryRepository
from repository.repositories.prediction_ledger_repository import PredictionLedgerRepository


def test_first_verified_time_survives_regrades(monkeypatch):
    from datetime import datetime
    from types import SimpleNamespace

    from repository.repositories import prediction_ledger_repository as ledger

    record = SimpleNamespace(settled_at=None)
    session = SimpleNamespace(query=lambda _: SimpleNamespace(
        filter_by=lambda **kw: SimpleNamespace(first=lambda: record)))
    first = datetime(2026, 12, 25, 23)
    monkeypatch.setattr(ledger, "utc_now", lambda: first)
    prop = SimpleNamespace(id=1, final_source="unmatched", final_result="Unknown", actual=None)
    PredictionLedgerRepository.settle(session, prop)
    assert record.settled_at is None
    prop.final_source, prop.final_result, prop.actual = "espn", "Win", 12
    PredictionLedgerRepository.settle(session, prop)
    assert record.settled_at == first
    monkeypatch.setattr(ledger, "utc_now", lambda: datetime(2026, 12, 27))
    prop.final_result, prop.actual = "Loss", 8
    PredictionLedgerRepository.settle(session, prop)
    assert record.settled_at == first
    assert (record.outcome, record.actual) == ("Loss", 8)


def test_saved_entry_records_versioned_prediction_and_appends_outcome(monkeypatch) -> None:
    from datetime import datetime

    from repository.repositories import prediction_ledger_repository as ledger

    prop = Prop(
        player=Player("Ledger Player", "AAA", "WNBA"),
        stat=StatType.POINTS,
        line=20.5,
        projection=22.0,
        edge=1.5,
        confidence=61.0,
        direction="Over",
        platform=Platform.PRIZEPICKS,
        game="AAA@BBB",
        game_time="2026-07-25T19:00:00Z",
        projection_source="verified_history_distribution",
        model_version="test-model-v1",
        feature_as_of="2026-07-25T12:00:00Z",
        forecast_snapshot={"sample_size": 30, "paid_eligible": True},
        forecast_paid_eligible=True,
    )
    entry_id = EntryRepository.save(
        Entry(platform=Platform.PRIZEPICKS, props=[prop]),
        status="Pending",
        entry_mode="paper",
    )

    before = [row for row in PredictionLedgerRepository.evidence_rows() if row["entry_id"] == entry_id]
    assert len(before) == 1
    assert before[0]["model_version"] == "test-model-v1"
    assert before[0]["result"] == ""

    first = datetime(2026, 12, 25, 23)
    monkeypatch.setattr(ledger, "utc_now", lambda: first)
    EntryRepository.settle(
        entry_id,
        "Win",
        leg_results=[{"actual": 24.0, "result": "Win", "source": "espn", "status": "played"}],
    )
    after = [row for row in PredictionLedgerRepository.evidence_rows() if row["entry_id"] == entry_id]

    assert after[0]["projection"] == 22.0
    assert after[0]["probability"] == 61.0
    assert after[0]["result"] == "Win"
    assert after[0]["actual"] == 24.0
    assert after[0]["settled_at"] == first
    monkeypatch.setattr(ledger, "utc_now", lambda: datetime(2026, 12, 27))
    EntryRepository.settle(
        entry_id, "Loss", correction_reason="Corrected ESPN box score",
        leg_results=[{"actual": 18.0, "result": "Loss", "source": "espn", "status": "played"}],
    )
    corrected = [row for row in PredictionLedgerRepository.evidence_rows() if row["entry_id"] == entry_id]
    assert len(corrected) == 1
    assert corrected[0]["settled_at"] == first
    assert (corrected[0]["result"], corrected[0]["actual"]) == ("Loss", 18.0)


def test_nba_points_minutes_shadow_remains_locked_after_settlement() -> None:
    shadow = {
        "model_version": MINUTES_SHADOW_VERSION,
        "shadow_only": True,
        "status": "shadow_evaluation",
        "sample_size": 7,
        "expected_points": 21.4,
        "probability": None,
    }
    prop = Prop(
        player=Player("NBA Ledger Player", "AAA", "NBA"),
        stat=StatType.POINTS,
        line=20.5,
        projection=22.0,
        edge=1.5,
        confidence=61.0,
        direction="Over",
        platform=Platform.PRIZEPICKS,
        game="AAA@BBB",
        game_time="2026-10-23T19:00:00Z",
        projection_source="verified_history_distribution",
        model_version="test-nba-model-v1",
        feature_as_of="2026-10-23T12:00:00Z",
        forecast_snapshot={"source": "verified_history_distribution", "features": {"nba_points_minutes_shadow": shadow}},
    )
    entry_id = EntryRepository.save(
        Entry(platform=Platform.PRIZEPICKS, props=[prop]),
        status="Pending",
        entry_mode="paper",
    )
    before = next(row for row in PredictionLedgerRepository.evidence_rows() if row["entry_id"] == entry_id)
    assert before["feature_snapshot"]["features"]["nba_points_minutes_shadow"] == shadow

    EntryRepository.settle(
        entry_id,
        "Win",
        leg_results=[{"actual": 24.0, "result": "Win", "source": "espn", "status": "played"}],
    )
    after = next(row for row in PredictionLedgerRepository.evidence_rows() if row["entry_id"] == entry_id)
    assert after["feature_snapshot"] == before["feature_snapshot"]
    assert after["result"] == "Win"


def test_unavailable_recheck_does_not_erase_verified_leg_result() -> None:
    prop = Prop(
        player=Player("Monotonic Result", "AAA", "WNBA"),
        stat=StatType.POINTS,
        line=20.5,
        projection=22.0,
        edge=1.5,
        confidence=61.0,
        direction="Over",
        platform=Platform.PRIZEPICKS,
        game="AAA@BBB",
        game_time="2026-07-25T19:00:00Z",
    )
    entry_id = EntryRepository.save(
        Entry(platform=Platform.PRIZEPICKS, props=[prop]),
        status="Pending",
        entry_mode="paper",
    )
    EntryRepository.settle(
        entry_id,
        "Win",
        leg_results=[{
            "actual": 24.0,
            "result": "Win",
            "source": "espn",
            "final_status": "played",
        }],
    )

    EntryRepository.store_settled_leg_results(entry_id, [{
        "actual": None,
        "result": "Unknown",
        "source": "unmatched",
        "final_status": "unknown",
    }])

    stored = next(entry for entry in EntryRepository.all() if entry["id"] == entry_id)["props"][0]
    assert stored["actual"] == 24.0
    assert stored["final_result"] == "Win"
    assert stored["final_source"] == "espn"
    assert stored["final_status"] == "played"
