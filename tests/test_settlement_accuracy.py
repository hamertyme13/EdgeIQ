import json
from contextlib import nullcontext

import pytest
from sqlalchemy.orm import sessionmaker

from analytics.pickem_payouts import PayoutConfirmationRequired, payout_schedule
from repository.repositories.entry_repository import EntryRepository


@pytest.mark.parametrize("platform", ["Sleeper", "DraftKings Pick6", "Unknown"])
def test_nonmatching_books_never_inherit_prizepicks(platform):
    assert payout_schedule(platform, "standard", 2) == {}
    assert payout_schedule(platform, "flex", 3) == {}


@pytest.mark.parametrize("void", ["DNP", "Push"])
@pytest.mark.parametrize("style", ["standard", "flex"])
def test_reduced_card_never_reuses_original_quote(void, style):
    legs = [{"result": "Win", "team": "A"}, {"result": "Win", "team": "B"}, {"result": void}]
    with pytest.raises(PayoutConfirmationRequired):
        EntryRepository._settlement_profit("Win", 10, 6, 3, payout_type=style, leg_results=legs,
                                            exact_schedule={"3": 6, "2": 1.5})
    legs[1]["result"] = "Loss"
    assert EntryRepository._settlement_profit("Loss", 10, 6, 3, payout_type=style,
                                              leg_results=legs) == ("Loss", -10)
    legs[1]["team"] = "A"
    assert EntryRepository._settlement_profit("Loss", 10, 6, 3, payout_type=style,
                                              leg_results=legs) == ("Push", 0)


def test_track_final_dnp_needs_payout_not_stats(monkeypatch):
    from web import app

    legs = [{"player": team, "team": team, "sport": "NBA", "stat": "Points", "line": 10.5,
             "direction": "Over", "game_time": "2025-01-01T00:00:00Z"} for team in ("A", "B", "C")]
    entry = {"id": 1, "platform": "PrizePicks", "wager": 10, "multiplier": 6,
             "average_confidence": 50, "average_edge": 0, "props": legs}
    monkeypatch.setattr(app, "_usable_final_stat_for_entry", lambda prop, entry: (
        {"status": "dnp", "source": "espn"} if prop["team"] == "C"
        else {"status": "played", "source": "espn", "actual": 12}))
    row = app._entry_progress_payload(entry, include_market_detail=False)
    assert row["completed_legs"] == 3
    assert row["settlement_sla"] == {"status": "clear", "overdue_legs": 0}
    assert row["tracker_status"] == "Payout needs confirmation"
    assert "Payout needs confirmation" in row["legs"][2]["settlement_note"]
    now = app.utc_now().replace(tzinfo=app.UTC)
    assert app._leg_settlement_sla(legs[2], None, now)["overdue"]
    stored = dict(legs[2], final_status="dnp", final_result="DNP", final_source="nba_injury_report")
    assert not app._leg_settlement_sla(stored, None, now)["overdue"]


@pytest.mark.parametrize("cents,result,profit", [(2500, "Win", 15), (1000, "Push", 0), (425, "Loss", -5.75)])
def test_track_revised_payout_is_bound_to_finals(db_session, monkeypatch, cents, result, profit):
    from repository.models.entry_model import EntryModel
    from repository.models.entry_prop_model import EntryPropModel
    from repository.repositories import entry_repository
    from web import app
    from web.schemas.entries import RevisedPayoutPayload

    monkeypatch.setattr(entry_repository, "SessionLocal", sessionmaker(bind=db_session.connection()))
    monkeypatch.setattr(EntryRepository, "_ensure_schema", lambda: None)
    monkeypatch.setattr(EntryRepository, "_sync_entry_to_bet_history", lambda entry: None)
    monkeypatch.setattr(app, "named_operation_lock", lambda name: nullcontext(True))
    monkeypatch.setattr(app.ResearchEvidenceRepository, "record_outcome", lambda entry: None)
    entry = EntryModel(platform="PrizePicks", average_confidence=50, average_edge=0, wager=10,
                       multiplier=6, payout_type="standard", status="Pending", entry_mode="real")
    db_session.add(entry)
    db_session.flush()
    for team in ("A", "B", "C"):
        db_session.add(EntryPropModel(entry_id=entry.id, player_name=team, team=team, sport="NBA",
                                      stat="Points", line=10.5, direction="Over", platform="PrizePicks"))
    db_session.flush()
    monkeypatch.setattr(app, "_usable_final_stat_for_entry", lambda prop, entry: (
        {"status": "dnp", "source": "espn"} if prop["team"] == "C"
        else {"status": "played", "source": "espn", "actual": 12}))
    pending = EntryRepository.get_by_id(entry.id)
    progress = app._entry_progress_payload(pending, include_market_detail=False)
    revision = progress["payout_revision"]
    assert revision
    assert not app._entry_progress_payload(dict(pending, entry_mode="paper"), False)["payout_revision"]
    payload = RevisedPayoutPayload(return_cents=cents, revision=revision, confirm=True)
    with pytest.raises(ValueError, match="changed"):
        app._confirm_revised_payout(entry.id, payload.model_copy(update={"revision": "0" * 64}))
    assert EntryRepository.get_by_id(entry.id)["status"] == "Pending"
    settled = app._confirm_revised_payout(entry.id, payload)
    assert (settled["result"], settled["profit"]) == (result, profit)
    saved = EntryRepository.get_by_id(entry.id)
    assert saved["multiplier"] == 6
    assert json.loads(saved["audit_snapshot"])["revised_payout"]["return_cents"] == cents
    with pytest.raises(ValueError, match="no longer pending"):
        app._confirm_revised_payout(entry.id, payload)
    legs = [dict(leg, result=leg["final_result"], source=leg["final_source"]) for leg in saved["props"]]
    assert EntryRepository.settle(entry.id, "Win", leg_results=legs)["profit"] == profit
    legs[0]["actual"] = 14
    with pytest.raises(PayoutConfirmationRequired):
        EntryRepository.settle(entry.id, "Win", leg_results=legs)
