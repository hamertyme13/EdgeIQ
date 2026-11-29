from datetime import UTC, datetime, timedelta

from services import provider_board_cache


def test_provider_board_survives_restart_without_promoting_stale_offers(tmp_path, monkeypatch):
    monkeypatch.setattr(provider_board_cache, "_ROOT", tmp_path)
    row = {"player": "Example", "league": "NBA", "line": 10.5}
    provider_board_cache.save_provider_board("PrizePicks", None, [row, {**row, "player": "Old", "stale": True}])
    provider_board_cache.save_provider_board("PrizePicks", None, [])

    restored = provider_board_cache.load_provider_board("PrizePicks", "NBA")
    assert [offer["player"] for offer in restored] == ["Example"]
    assert restored[0]["_generator_pool_source"] == "saved_provider_board"
    assert provider_board_cache.load_provider_board("PrizePicks", "NFL") == []
    assert provider_board_cache.load_provider_board("Underdog", "NBA") == []
    assert provider_board_cache.load_provider_board(
        "PrizePicks", "NBA", now=datetime.now(UTC) + timedelta(minutes=31),
    ) == []
