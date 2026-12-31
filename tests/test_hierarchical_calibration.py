from analytics.hierarchical_calibration import calibrate_probability, prepare_calibration


def test_stat_aliases_share_calibration_without_inflating_independent_samples():
    rows = [
        {
            "player": f"Player {index}",
            "sport": "NBA",
            "stat": "Rebounds + Assists" if index % 2 else "Rebs+Asts",
            "platform": "PrizePicks",
            "direction": "Over",
            "projection_source": "verified_history_distribution",
            "line": 12.5,
            "game": "ATL @ DEN",
            "game_time": "2026-12-12T22:00:00Z",
            "result": "Win" if index % 2 else "Loss",
            "outcome_source": "espn",
        }
        for index in range(100)
    ]

    def check(stat, evidence):
        params = dict(
            sport="NBA", stat=stat, provider="PrizePicks", direction="Over",
            projection_source="verified_history_distribution", rows=evidence,
        )
        result = calibrate_probability(0.60, **params)
        assert result == calibrate_probability(0.60, **params, index=prepare_calibration(evidence))
        return result

    duplicate = {**rows[0], "stat": "Rebounds + Assists"}
    other_stat = {**rows[0], "stat": "Pts+Rebs"}
    below = check("RA", rows[:99] + [duplicate, other_stat])
    assert below["segment_sample_size"] == 99
    assert below["paid_eligible"] is False

    alias = check("Rebs+Asts", rows + [duplicate, other_stat])
    assert alias == check("Rebounds + Assists", rows)
    assert alias["segment_sample_size"] == alias["sample_size"] == 100
    assert alias["tier"] == "sport_stat_provider_direction_source"
    assert alias["paid_eligible"] is True
