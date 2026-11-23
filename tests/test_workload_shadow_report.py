from datetime import UTC, datetime, timedelta

from analytics.workload_shadow_report import workload_shadow_report


def test_report_excludes_post_start_forecasts_and_duplicate_player_games():
    start = datetime(2026, 11, 20, 20, tzinfo=UTC)
    row = {"model_version": "v1", "status": "Win", "player": "Example", "game": "A @ B",
           "game_time": start, "predicted_at": start - timedelta(hours=1),
           "settled_at": start + timedelta(hours=4), "probability": 60, "actual": 25,
           "line": 21.5, "direction": "Over", "outcome_source": "espn"}
    result, = workload_shadow_report([row, {**row, "line": 22.5},
                                      {**row, "predicted_at": start},
                                      {**row, "status": "shadow_pending"}])
    assert result["verified_outcomes"] == result["duplicate_decisions"] == result["excluded"] == 1
    assert result["statuses"]["shadow_pending"] == 1
    assert result["brier"] is None
    assert result["status"] == "collecting_evidence"


def test_report_scores_only_the_qualified_version():
    start = datetime(2026, 11, 20, 20, tzinfo=UTC)
    rows = []
    for day in range(5):
        game = start + timedelta(days=day)
        for player in range(6):
            rows.append({"model_version": "v1", "status": "Win", "player": f"Player {player}", "game": "A @ B",
                         "game_time": game, "predicted_at": game - timedelta(hours=1),
                         "settled_at": game + timedelta(hours=4), "probability": 60,
                         "actual": 25, "line": 21.5, "direction": "Over", "outcome_source": "espn"})
    first, second = workload_shadow_report([*rows, {**rows[0], "model_version": "v2"}])
    assert (first["verified_outcomes"], first["game_dates"], first["brier"]) == (30, 5, 0.16)
    assert first["coin_flip_brier"] == 0.25
    assert second["status"] == "collecting_evidence"


def test_pending_report_distinguishes_due_waiting_and_missing_start():
    now = datetime(2026, 11, 21, 1, tzinfo=UTC)
    pending = {"model_version": "v1", "status": "shadow_pending"}
    result, = workload_shadow_report([
        {**pending, "game_time": now - timedelta(hours=4)},
        {**pending, "game_time": now - timedelta(hours=1)},
        pending,
    ], now=now)
    assert result["settlement_readiness"] == {
        "due": 1, "waiting_for_window": 1, "missing_start": 1,
        "next_window_opens": "2026-11-21T04:00:00+00:00",
    }
