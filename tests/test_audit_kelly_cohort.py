import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from scripts.audit_kelly_cohort import evidence_gaps
from web.application.bankroll_service import capture_kelly_evidence


def test_ledger_payout_and_confidence_estimates_do_not_qualify():
    now = datetime.now(UTC)
    entry = SimpleNamespace(placed_at=now, settled_at=now + timedelta(hours=3), audit_snapshot=json.dumps({
        "payout_analysis": {"source": "user_entered_payout", "verified": True},
        "model_payout_analysis": {"all_hit_probability": 80},
    }))
    leg = SimpleNamespace(final_source="ESPN", final_result="Win", actual=25)
    assert evidence_gaps(entry, [leg]) == [
        "exact_provider_payout_missing",
        "validated_settlement_distribution_missing",
        "preplacement_evidence_timestamp_missing_or_invalid",
    ]
    leg.final_source = "projection_estimate"
    assert "verified_leg_results_incomplete" in evidence_gaps(entry, [leg])


def test_capture_preserves_selected_platform_without_qualifying_estimates():
    now = datetime.now(UTC)
    evidence = capture_kelly_evidence({
        "platform_value": {"platforms": [
            {"platform": "Underdog", "payout_analysis": {"payouts": {"2": 9}}},
            {"platform": "PrizePicks", "payout_analysis": {"payouts": {"2": 3}},
             "payout_evidence": {"source": "user_entered_payout"}},
        ]},
        "model_payout_analysis": {"all_hit_probability": 48},
        "kelly_preview": {"stake": 0, "reason": "unverified_payout"},
    }, captured_at=now.isoformat(), platform="PrizePicks")
    assert evidence["payout"]["payouts_by_win_count"] == {"2": 3}
    assert evidence["payout"]["source"] == "user_entered_payout"
    assert evidence["probability"]["estimated_all_hit_pct"] == 48
    entry = SimpleNamespace(
        placed_at=now + timedelta(seconds=1), settled_at=now + timedelta(hours=3),
        audit_snapshot=json.dumps({"kelly_evidence": evidence}),
    )
    leg = SimpleNamespace(final_source="ESPN", final_result="Win", actual=25)
    assert evidence_gaps(entry, [leg]) == [
        "exact_provider_payout_missing", "validated_settlement_distribution_missing",
    ]
