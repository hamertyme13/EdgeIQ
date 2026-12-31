from datetime import UTC, datetime

from models.bet import Bet
from services.dashboard import _month_key, monthly_dashboard_performance, monthly_entry_outcomes, monthly_profit_log


def test_standard_lines_only_count_recommendations_by_placement_month():
    hit = {"player": "A", "sport": "NBA", "stat": "Points", "line": 10.5, "direction": "Over",
           "game": "ATL @ DEN", "game_time": "2026-11-01T03:30:00Z", "actual": 12,
           "line_offer_type": "standard", "final_result": "Win", "final_source": "espn"}
    miss = {**hit, "player": "B", "final_result": "Loss", "actual": 8}
    card = {"placed_at": "2026-11-01T03:00:00Z", "settled_at": "2026-11-02T00:00:00Z",
            "status": "Settled", "entry_mode": "paper", "recommended_by_app": True,
            "result": "Loss", "wager": 1, "profit": 0, "props": [hit, miss]}
    rows = [
        card, {**card, "result": "Win", "props": [hit, {**miss, "line_offer_type": "goblin"}]},
        {**card, "entry_mode": "real", "result": "Win", "props": [hit, {**hit, "player": "C"}]},
        {**card, "recommended_by_app": False, "props": [{**miss, "player": "D"}]},
        {**card, "status": "Pending", "props": [{**hit, "player": "E", "final_source": "unmatched"}]},
    ]
    report = monthly_dashboard_performance([], rows, "2026-10")["recommendation_accuracy"]["standard_lines"]
    assert report["paper"]["props"] == {"wins": 1, "losses": 1, "conflicts": 0}
    assert report["paper"]["cards"] == {"wins": 0, "losses": 1, "pending": 1, "pushes": 0, "mixed_excluded": 1}
    assert report["paid"]["props"]["wins"] == 2
    assert report["paid"]["cards"]["wins"] == 1
    later = monthly_dashboard_performance([], rows, "2026-11")["recommendation_accuracy"]["standard_lines"]
    assert later["paid"]["cards"]["wins"] == 0


def test_monthly_outcomes_separates_cards_legs_and_unresolved_evidence():
    win = {"final_result": "Win", "final_source": "espn"}
    loss = {"final_result": "Loss", "final_source": "espn"}
    estimate = {"final_result": "Loss", "final_source": "projection_estimate"}
    entry = {"placed_at": "2026-11-01T03:00:00Z", "settled_at": "2026-11-02T00:00:00Z", "status": "Settled"}
    report = monthly_entry_outcomes([
        {**entry, "entry_mode": "paper", "result": "Loss", "props": [win, loss]},
        {**entry, "entry_mode": "paper", "result": "Loss", "props": [win, estimate]},
        {**entry, "result": "Loss", "props": [win, win]},
        {**entry, "status": "Pending", "props": [win, {}]},
    ])
    row, = report["months"]
    assert row["month"] == "2026-10"
    assert row["paper"]["cards"] == {"wins": 0, "losses": 1, "neutral": 0, "unresolved": 1}
    assert row["paper"]["legs"] == {"wins": 2, "losses": 1, "neutral": 0, "unresolved": 1}
    assert row["paid"]["cards"]["unresolved"] == 2
    assert row["paid"]["legs"]["wins"] == 3


def _entry(result, when, *, mode="real", recommended=False, status="Settled"):
    return {
        "status": status,
        "result": result,
        "entry_mode": mode,
        "recommended_by_app": recommended,
        "wager": 10.0 if mode == "real" else 0.0,
        "profit": 20.0 if result == "Win" and mode == "real" else -10.0 if result == "Loss" and mode == "real" else 0.0,
        "settled_at": when if status == "Settled" else None,
        "placed_at": when,
        "platform": "PrizePicks",
        "props": [],
        "audit_snapshot": {"model_payout_analysis": {"all_hit_probability": 65.0}},
    }


def test_today_performance_resets_on_month_boundary_without_losing_history():
    september = datetime(2026, 9, 30, 23, 0, tzinfo=UTC)
    october = datetime(2026, 10, 1, 5, 0, tzinfo=UTC)
    bets = [
        Bet("WNBA", "A-B", "A points", -110, 10, "Win", 9.09, "PrizePicks", "Points", 65, created_at=september),
    ]
    entries = [
        _entry("Win", september, recommended=True),
        _entry("Loss", october, recommended=True),
        _entry("Win", october, mode="paper"),
        _entry(None, october, status="Pending", recommended=True),
    ]

    current = monthly_dashboard_performance(bets, entries, "2026-10")
    previous = monthly_dashboard_performance(bets, entries, "2026-09")

    assert current["record"] == "0-1"
    assert current["profit"] == -10.0
    assert current["roi"] == -100.0
    assert current["current_streak"] == -1
    assert current["recommendation_accuracy"]["pending"] == 1
    assert current["recommendation_accuracy"]["accuracy"] == 50.0
    assert current["paper"]["accuracy"] == 100.0
    assert previous["record"] == "2-0"
    assert previous["recommendation_accuracy"]["accuracy"] == 100.0


def test_monthly_accuracy_keeps_all_evaluated_and_sixty_plus_separate():
    september = datetime(2026, 9, 30, 23, 0, tzinfo=UTC)
    october = datetime(2026, 10, 1, 5, 0, tzinfo=UTC)
    low_loss = _entry("Loss", october, mode="paper")
    low_loss["audit_snapshot"] = {"model_payout_analysis": {"all_hit_probability": 45.0}}
    entries = [_entry("Loss", september), _entry("Win", october), low_loss]

    current = monthly_dashboard_performance([], entries, "2026-10")["recommendation_accuracy"]
    previous = monthly_dashboard_performance([], entries, "2026-09")["recommendation_accuracy"]

    assert (current["accuracy"], current["decisions"]) == (100.0, 1)
    assert (current["all_evaluated"]["accuracy"], current["all_evaluated"]["decisions"]) == (50.0, 2)
    assert (previous["accuracy"], previous["all_evaluated"]["accuracy"]) == (0.0, 0.0)


def test_high_score_accuracy_backfills_saved_scores_by_placement_month():
    october = datetime(2026, 10, 31, 22, 0, tzinfo=UTC)
    november = datetime(2026, 11, 2, 17, 0, tzinfo=UTC)
    december = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
    high_win = _entry("Win", november, mode="paper")
    high_win["audit_snapshot"]["recommendation"] = {"score": 139}
    high_loss = _entry("Loss", november)
    high_loss["audit_snapshot"] = '{"recommendation":{"score":91}}'
    high_loss["settled_at"] = december
    low = _entry("Win", november)
    low["audit_snapshot"]["recommendation"] = {"score": 89.9}
    no_score = _entry("Win", november)
    older = _entry("Win", october)
    older["audit_snapshot"]["recommendation"] = {"score": 120}

    result = monthly_dashboard_performance([], [high_win, high_loss, low, no_score, older], "2026-11")
    cohort = result["recommendation_accuracy"]["high_edgeiq_score"]
    assert (cohort["wins"], cohort["losses"], cohort["accuracy"], cohort["tracked"]) == (1, 1, 50.0, 2)


def test_month_rollover_uses_eastern_calendar_day():
    assert _month_key("2026-10-01T01:00:00Z") == "2026-09"
    assert _month_key("2026-10-01T05:00:00Z") == "2026-10"
    assert _month_key(None) == ""
    assert _month_key("date unavailable") == ""


def test_undated_legacy_outcome_does_not_pollute_current_month():
    undated = Bet("WNBA", "A-B", "A points", -110, 10, "Win", 9.09, "PrizePicks", "Points", 65)

    assert monthly_dashboard_performance([undated], [], "2026-10")["record"] == "0-0"
    assert monthly_profit_log([undated], [])["months"] == []


def test_paper_bet_does_not_enter_paid_monthly_profit():
    paper = Bet(
        "WNBA", "A-B", "A points", -110, 10, "Win", 9.09, "PrizePicks", "Points", 65,
        entry_mode="paper", created_at=datetime(2026, 10, 2, tzinfo=UTC),
    )

    assert monthly_dashboard_performance([paper], [], "2026-10")["record"] == "0-0"
    assert monthly_profit_log([paper], [])["months"] == []
