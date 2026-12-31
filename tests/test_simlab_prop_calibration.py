from datetime import UTC, datetime

from analytics.simlab_prop_calibration import evaluate

CUTOFF = datetime(2026, 12, 25, tzinfo=UTC)


def record(index, *, late=False, **changes):
    day = 26 if late else 20
    row = {
        "id": index, "entry_prop_id": index, "entry_id": index // 2, "card_size": 2,
        "sport": "NBA", "line_offer_type": "standard", "outcome_source": "espn",
        "legacy_quarantined": False, "outcome": "Loss", "actual": 8, "line": 10.5,
        "direction": "Over", "probability": 65, "status": "Settled", "model_version": "test",
        "game": "ATL @ DEN", "independent_market_key": str(index),
        "placed_at": datetime(2026, 12, day, 12, tzinfo=UTC),
        "predicted_at": datetime(2026, 12, day, 12, tzinfo=UTC),
        "feature_as_of": f"2026-12-{day}T11:00:00Z", "game_time": f"2026-12-{day}T19:00:00Z",
        "settled_at": datetime(2026, 12, day, 23, tzinfo=UTC),
        "card_settled": datetime(2026, 12, day, 23, tzinfo=UTC),
    }
    return {**row, **changes}


def test_calibration_separates_sports_and_excludes_duplicate_and_late_evidence():
    rows = [record(i) for i in range(20)]
    rows += [record(20, late=True), record(21, late=True), record(22, late=True, independent_market_key="20"),
             record(23, late=True, independent_market_key="21"), record(24, late=True, outcome="Push"),
             record(25, late=True, feature_as_of="2026-12-26T20:00:00Z"),
             record(26, late=True, sport="NFL"), record(27, late=True, line_offer_type="goblin")]
    result = evaluate(rows, CUTOFF)
    assert result["props"]["NBA"]["n"] == 2
    assert result["props"]["NBA"]["challenger_pct"] < 65
    assert "NFL" not in result["props"]
    assert result["cards"][2]["n"] == 1
    assert result["cards"][2]["baseline_pct"] == 42.25
    assert result["cards"][2]["hits"] == 0


def test_regrade_timestamp_cannot_enter_strict_training_early():
    rows = [record(i, settled_at=datetime(2026, 12, 27, tzinfo=UTC)) for i in range(20)]
    rows += [record(20, late=True), record(21, late=True)]
    assert not evaluate(rows, CUTOFF)["props"]
    assert evaluate(rows, CUTOFF, retrospective=True)["props"]["NBA"]["training"] == 20


def test_frozen_replay_never_refits_and_keeps_mixed_cards_separate(monkeypatch):
    from analytics import simlab_prop_calibration as lab

    monkeypatch.setattr(lab, "_fit", lambda rows: (_ for _ in ()).throw(AssertionError("refit")))
    rows = [record(20, late=True), record(21, late=True, model_version="different")]
    result = evaluate(rows, CUTOFF, frozen_offsets=lab.FROZEN_OFFSETS)
    assert result["frozen"]
    assert result["props"]["NBA"]["shift"] == lab.FROZEN_OFFSETS["NBA"]
    assert len(result["by_version"]) == 2
    assert result["cards_by_version"]["NBA · mixed"][2]["n"] == 1
    assert result["by_slate"]["NBA · 2026-12-26"]["n"] == 2
