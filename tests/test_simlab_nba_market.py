import json
import sys
from datetime import UTC, datetime, timedelta

import pytest

import analytics.simlab_nba_market as market_module
import scripts.validate_simlab_minutes as validation_cli
import services.odds as odds
from data.providers.cache import CachedResponse
from scripts import capture_simlab_nba_quotes as live_quotes
from scripts.validate_simlab_minutes import freeze, score


def _inputs(market: str) -> tuple[dict, list[dict], dict, dict, datetime]:
    start = datetime(2026, 12, 18, 1, tzinfo=UTC)
    captured = start - timedelta(minutes=4)
    now = start - timedelta(minutes=2)
    offer = {
        "kind": "offer", "espn_player_id": "player", "espn_game_id": "target",
        "snapshot_id": "offer", "player_key": "testplayer", "market": market, "line": 5.5,
        "game": "ATL @ DEN", "game_start": start.isoformat(), "captured_at": captured.isoformat(),
    }
    final = {
        "kind": "final", "source": "espn", "player_id": "player", "game_id": "target",
        "market": market, "value": 6, "game_start": start.isoformat(),
        "available_at": (start + timedelta(hours=3)).isoformat(),
    }
    history = [
        final | {"game_id": str(day), "value": 5 + day % 3,
                 "game_start": (start - timedelta(days=day)).isoformat(),
                 "available_at": (start - timedelta(days=day, hours=-3)).isoformat()}
        for day in range(1, 19)
    ]
    event = {
        "id": "odds-event", "sport_key": "basketball_nba", "away_team": "Atlanta Hawks",
        "home_team": "Denver Nuggets", "commence_time": start.isoformat(),
        "bookmakers": [{"key": "draftkings", "markets": [{
            "key": f"player_{market}", "last_update": (captured - timedelta(seconds=15)).isoformat(),
            "outcomes": [
                {"description": "Test Player", "name": "Over", "price": -120, "point": 5.5},
                {"description": "Test Player", "name": "Under", "price": 110, "point": 5.5},
            ],
        }]}],
    }
    quote = {"kind": "sportsbook_event", "source": "The Odds API", "espn_game_id": "target",
             "captured_at": (captured + timedelta(minutes=1)).isoformat(), "event": event}
    return offer, history, final, quote, now


@pytest.mark.parametrize("market", ["points", "rebounds", "assists"])
def test_market_comparison_locks_no_vig_and_poisson_before_tipoff(market):
    offer, history, final, quote, now = _inputs(market)
    artifact = freeze({"records": [offer]}, history + [final], now, comparison="market", market_quotes=[quote])
    row, = artifact["records"]
    assert row["evidence"]["samples"] == 15
    assert "target" not in row["evidence"]["game_ids"]
    assert row["evidence"]["market_quote"]["book_count"] == 1
    assert row["probabilities"]["market_no_vig"] == {"over": 0.5339, "under": 1 - 0.5339, "push": 0}
    report = score(artifact, [final])
    assert report["forecast_results"][0]["probabilities"] == row["probabilities"]
    assert report["forecast_results"][0]["outcome"] == "over"
    assert {item["model"] for item in report["scores"]} == {"market_no_vig", "poisson_recent"}
    assert not score(artifact, [final, final | {"value": 7}])["scores"]


def test_market_comparison_excludes_ineligible_quotes_and_push_lines():
    offer, history, final, quote, now = _inputs("rebounds")

    def run(target, quotes):
        return freeze({"records": [target]}, history, now, comparison="market", market_quotes=quotes)

    assert run(offer | {"line": 5}, [quote])["excluded"] == {"not_a_half_point_line": 1}
    old = offer | {"captured_at": (now - timedelta(minutes=10)).isoformat()}
    assert run(old, [quote])["excluded"] == {"offer_outside_capture_window": 1}
    for bad in (
        quote | {"captured_at": final["available_at"]},
        quote | {"espn_game_id": "wrong"},
        quote | {"event": quote["event"] | {"commence_time": final["available_at"]}},
        quote | {"event": quote["event"] | {"home_team": "Boston Celtics"}},
    ):
        assert run(offer, [bad])["excluded"] == {"no_fresh_paired_exact_line_prices": 1}
    outcomes = quote["event"]["bookmakers"][0]["markets"][0]["outcomes"]
    outcomes[1]["point"] = 6.5
    assert run(offer, [quote])["excluded"] == {"no_fresh_paired_exact_line_prices": 1}


def test_cached_market_capture_keeps_original_verification_time_and_has_no_network_fallback(monkeypatch):
    offer, _, _, quote, now = _inputs("points")
    event = quote["event"]
    seen = []

    def read(key):
        seen.append(key)
        if "/events?" in key:
            return CachedResponse([event], False, 60, verified_at=quote["captured_at"])
        return CachedResponse(event, False, 60, verified_at=quote["captured_at"])

    monkeypatch.setattr(odds, "read_cached_json", read)
    monkeypatch.setattr(odds, "_interactive_json", lambda *_a, **_kw: pytest.fail("network access attempted"))
    records = market_module.capture_cached_quotes([offer, offer | {"snapshot_id": "other"}], now)
    assert records == [quote]
    assert len(seen) == 2 and "markets=player_points" in seen[1]
    assert not market_module.capture_cached_quotes([offer], now + timedelta(minutes=15))


@pytest.mark.parametrize("market", ["points", "rebounds", "assists"])
def test_offset_requires_unique_pregame_schedule_and_preserves_espn_cutoff(market):
    offer, history, _, quote, now = _inputs(market)
    start = datetime.fromisoformat(offer["game_start"])
    event = quote["event"] | {"commence_time": (start + timedelta(minutes=10)).isoformat()}
    schedule = {
        "source": "espn", "sport": "NBA", "provider_event_id": "target", "state": "pre",
        "game_time": offer["game_start"], "observed_at": offer["captured_at"],
        "away_team": "Atlanta Hawks", "home_team": "Denver Nuggets",
    }
    reconciled = quote | {"event": event, "espn_schedule": schedule, "odds_events": [event]}
    report = freeze({"records": [offer]}, history, now, comparison="market", market_quotes=[reconciled])
    row, = report["records"]
    assert row["game_start"] == offer["game_start"]
    assert row["evidence"]["market_quote"]["schedule_offset_minutes"] == 10
    assert row["evidence"]["market_quote"]["odds_start"] == event["commence_time"]
    assert market_module.no_vig_evidence(offer, [reconciled], start)[0] is None
    for bad in (
        quote | {"event": event},
        reconciled | {"espn_schedule": schedule | {"state": "in"}},
        reconciled | {"espn_schedule": schedule | {"observed_at": now.isoformat()}},
        reconciled | {"odds_events": [event, event | {"id": "other-game"}]},
        reconciled | {"odds_events": [event | {"id": "other-game"}]},
        reconciled | {"espn_schedule": schedule | {"away_team": "Denver Nuggets", "home_team": "Atlanta Hawks"}},
        reconciled | {"odds_events": [event | {"commence_time": (start + timedelta(minutes=11)).isoformat()}]},
    ):
        assert market_module.no_vig_evidence(offer, [bad], now)[0] is None


def test_live_capture_requests_one_combined_quote_for_pregame_event(monkeypatch):
    offer, _, _, quote, now = _inputs("points")
    start = datetime.fromisoformat(offer["game_start"])
    event = quote["event"] | {"commence_time": (start + timedelta(minutes=10)).isoformat()}
    schedule = {"source": "espn", "sport": "NBA", "provider_event_id": "target",
                "game_time": offer["game_start"], "away_team": event["away_team"], "home_team": event["home_team"]}
    state = {"state": "pre"}
    calls = []

    class FixedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    def get(url, *, params, timeout):
        calls.append((url, params.get("markets")))

        class Response:
            ok = True

            def json(self):
                return [event] if url.endswith("/events") else event

        return Response()

    monkeypatch.setattr(live_quotes, "datetime", FixedClock)
    monkeypatch.setattr(live_quotes, "_scoreboard",
                        lambda *_a, **_kw: {"events": [{"id": "target", "status": {"type": state}}]})
    monkeypatch.setattr(live_quotes, "fetch_game_times", lambda *_a: [schedule])
    monkeypatch.setattr(live_quotes.requests, "get", get)
    captured, = live_quotes.capture([offer, offer | {"market": "assists"}], "test-key")
    assert captured["event"] == event
    assert len(calls) == 2 and calls[-1][1] == "player_points,player_rebounds,player_assists"
    assert market_module.no_vig_evidence(offer, [captured], now)[0]["schedule_offset_minutes"] == 10
    state["state"] = "in"
    assert not live_quotes.capture([offer], "test-key")
    assert len(calls) == 2


def test_market_cli_records_quote_hash_and_scores_the_saved_pair(tmp_path, monkeypatch):
    offer, history, final, quote, now = _inputs("rebounds")

    class FixedClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz)

    def artifact(name, records):
        path = tmp_path / name
        path.write_text(json.dumps({"schema_version": 1, "research_only": True, "records": records}))
        return path

    offers = artifact("offers.json", [offer])
    evidence = artifact("history.json", history)
    quotes = artifact("quotes.json", [quote])
    frozen = tmp_path / "frozen.json"
    monkeypatch.setattr(validation_cli, "datetime", FixedClock)
    monkeypatch.setattr(sys, "argv", [
        "validate_simlab_minutes", "freeze", "--comparison", "market", "--input", str(offers),
        "--evidence", str(evidence), "--market-quotes", str(quotes), "--output", str(frozen),
    ])
    validation_cli.main()
    forecast = json.loads(frozen.read_text())
    assert forecast["input_sha256"]["market_quotes"] == validation_cli.read_capture(quotes)[1]
    result = artifact("final.json", [final])
    report = tmp_path / "report.json"
    monkeypatch.setattr(sys, "argv", [
        "validate_simlab_minutes", "score", "--input", str(frozen), "--evidence", str(result), "--output", str(report),
    ])
    validation_cli.main()
    scored = json.loads(report.read_text())
    assert scored["forecast_results"][0]["probabilities"] == forecast["records"][0]["probabilities"]


@pytest.mark.parametrize("market", ["points", "rebounds", "assists"])
def test_sharpapi_uses_two_fresh_prices_from_one_book_at_the_exact_line(market):
    offer, history, _, _, now = _inputs(market)
    observed = now - timedelta(seconds=20)
    game = {"source": "espn", "sport": "NBA", "state": "pre", "provider_event_id": "target",
            "game_time": offer["game_start"], "observed_at": offer["captured_at"],
            "away_team": "Atlanta Hawks", "home_team": "Denver Nuggets"}
    row = {"league": "nba", "event_id": "sharp-event", "event_start_time": offer["game_start"],
           "away_team": game["away_team"], "home_team": game["home_team"],
           "market_type": f"player_{market}", "sportsbook": "draftkings", "line": 5.5,
           "is_live": False, "is_active": True, "is_main_line": True, "is_stale_pregame_price": False,
           "player_id": "123", "player_name": "Test Player", "timestamp": observed.isoformat()}
    over = row | {"selection_type": "over", "odds_american": -120,
                  "price_updated_at": (observed - timedelta(seconds=5)).isoformat()}
    under = row | {"selection_type": "under", "odds_american": 110,
                   "price_updated_at": (observed - timedelta(seconds=10)).isoformat()}
    quote = {"kind": "sportsbook_event", "source": "SharpAPI", "espn_game_id": "target",
             "captured_at": observed.isoformat(), "espn_schedule": game, "rows": [over, under]}
    report = freeze({"records": [offer]}, history, now, comparison="market", market_quotes=[quote])
    result, = report["records"]
    evidence = result["evidence"]["market_quote"]
    assert evidence["source"] == "SharpAPI"
    assert evidence["oldest_quote_at"] == under["price_updated_at"]
    assert market_module.no_vig_evidence(offer, [quote], datetime.fromisoformat(offer["game_start"]))[0] is None
    for bad in (
        under | {"sportsbook": "fanduel"}, under | {"line": 6.5}, under | {"event_id": "other"},
        under | {"is_live": True}, under | {"player_id": "456"},
        under | {"price_updated_at": (now - timedelta(minutes=6)).isoformat()},
    ):
        assert market_module.no_vig_evidence(offer, [quote | {"rows": [over, bad]}], now)[0] is None
    stale = under | {"price_updated_at": (now - timedelta(minutes=6)).isoformat()}
    report = freeze({"records": [offer]}, history, now, comparison="market",
                    market_quotes=[quote | {"rows": [over, stale]}])
    assert report["market_quote_exclusions"] == {market: {"sharpapi_exact_pair_price_not_fresh": 1}}
    duplicate = under | {"odds_american": 115}
    assert market_module.no_vig_evidence(
        offer, [quote | {"rows": [over, under, duplicate]}], now,
    ) == (None, "conflicting_sharpapi_exact_line_prices")
