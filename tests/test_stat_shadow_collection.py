from types import SimpleNamespace

import pytest

from services import stat_shadow_collection as collection


@pytest.mark.parametrize("sport", collection.MARKETS)
def test_workload_shadow_capture_is_explicit_and_excludes_market_prior(monkeypatch, sport):
    offer = {"player": "Example", "line": 12.5, "game_time": "2099-01-01T20:00:00Z",
             "game": "A @ B", "team": "A"}
    monkeypatch.setattr(collection.BoardOfferRepository, "stat_shadow_candidates", lambda *args, **kwargs: {
        "day": "2099-01-01", "candidates": [offer, {**offer, "player": "Unverified"}],
        "scan_limit_reached": False,
    })
    monkeypatch.setattr(collection, "forecast_prop", lambda player, *args, **kwargs: SimpleNamespace(
        source="market_prior" if player == "Unverified" else "verified_history_distribution",
        probability=55.0, projection=13.0, model_version="test-v1", snapshot=lambda: {"locked": True},
    ))
    writes = []
    monkeypatch.setattr(collection.ModelRehabilitationRepository, "queue_shadow",
                        lambda rows, **kw: writes.append((rows, kw)) or {"created": len(rows)})
    preview = collection.collect_stat_shadow(sport)
    assert preview["qualified"] == preview["skipped_unverified"] == 1
    assert not writes
    assert collection.collect_stat_shadow(sport, apply=True)["created"] == 1
    assert writes[0][1]["model_version"] == f"workload-stat-board/{sport.lower()}/test-v1"
    assert writes[0][0][0]["forecast_snapshot"] == {"locked": True}
