from datetime import UTC, datetime, timedelta

from analytics.backtesting import _walk_forward_validation


def test_walk_forward_excludes_results_that_were_not_known_yet():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    entries = []
    for index in range(22):
        placed = start + timedelta(days=index)
        settled = placed + timedelta(days=1)
        if index == 0:
            settled = start + timedelta(days=60)
        entries.append({
            "id": index + 1,
            "status": "Settled",
            "result": "Win" if index % 2 == 0 else "Loss",
            "placed_at": placed,
            "settled_at": settled,
            "props": [{"confidence": 60.0, "sport": "WNBA"}],
        })

    result = _walk_forward_validation(entries)
    first_prediction = next(row for row in result["predictions"] if row["entry_id"] == 12)

    assert result["leakage_free"] is True
    assert first_prediction["train_count"] == 10


def test_walk_forward_includes_same_time_finals_but_not_same_time_placements():
    start = datetime(2026, 1, 1, tzinfo=UTC)
    target_time = start + timedelta(days=1)

    def row(entry_id, placed, settled, result, sport="NBA"):
        return {"id": entry_id, "placed_at": placed, "settled_at": settled, "result": result,
                "props": [{"confidence": 60.0, "sport": sport}]}

    entries = [row(i, start, target_time, "Win", "NHL") for i in range(1, 5)]
    entries += [
        row(5, start, target_time, "Loss"),
        row(6, target_time, start, "Loss"),
        row(7, target_time, target_time, "Win"),
        row(8, start, target_time + timedelta(seconds=1), "Loss"),
        row(9, start, None, "Win"),
    ]
    result = _walk_forward_validation(entries, minimum_train=5)
    predictions = result["predictions"]
    assert [row["entry_id"] for row in predictions] == [6, 7]
    assert all(row["train_count"] == row["segment_count"] == 5 for row in predictions)
    assert all(row["calibrated_probability"] == 67.7 for row in predictions)

