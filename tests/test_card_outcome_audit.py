from analytics.card_outcome_audit import audit_card_outcomes
from repository.repositories.entry_repository import EntryRepository


def test_card_payout_and_all_hit_outcomes_are_separate():
    prop = {"player": "Example", "sport": "NBA", "stat": "Points", "game": "A @ B",
            "game_time": "2026-11-20T20:00:00Z", "line": 20.5, "direction": "Over",
            "final_source": "espn", "final_result": "Win", "actual": 22}
    paper = {"entry_mode": "paper", "status": "Settled", "result": "Win"}
    paid = {**paper, "entry_mode": "real", "result": "Loss"}
    report = audit_card_outcomes([
        ({**paper, "props": [prop, {**prop, "player": "Other", "final_result": "Loss", "actual": 18}]}, 25),
        ({**paid, "props": [prop, {**prop, "player": "Missing", "final_result": ""}]}, 35),
        ({**paper, "props": [prop, {**prop, "player": "Void", "final_result": "DNP"}]}, 40),
    ])
    assert report["verified_legs"] == {"wins": 1, "losses": 1, "conflicts": 0}
    assert report["decisions_with_unresolved_legs"] == 1
    assert report["card_results"] == [
        {"mode": "paid", "legs": 2, "wins": 0, "losses": 1},
        {"mode": "paper", "legs": 2, "wins": 2, "losses": 0},
    ]
    assert report["all_hit_calibration"] == [
        {"mode": "paper", "legs": 2, "samples": 1, "predicted_pct": 25,
         "observed_pct": 0, "brier": 0.0625},
    ]


def test_score_comparison_separates_scales_and_versions():
    def row(score, version):
        return {"status": "Settled", "result": "Win",
                "audit_snapshot": {"score_version": version, "recommendation": {"score": score}}}

    result = EntryRepository._recommendation_accuracy([row(92, "v1"), row(93, "v2"), row(139, "legacy")])
    assert set(result["high_score_by_version"]) == {"v1", "v2"}
    assert result["high_score_out_of_scale"]["tracked"] == 1
