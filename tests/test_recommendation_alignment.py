import os
from datetime import UTC, datetime, timedelta

import pytest

from services.recommendation_alignment import align_offers, shared_picks


@pytest.fixture
def briefing():
    now = datetime.now(UTC)
    offer = {
        "platform": "PrizePicks", "league": "NBA", "sport": "NBA", "stat": "Rebounds",
        "game_time": (now + timedelta(hours=1)).isoformat(), "game": "ATL @ DEN",
        "provider_event_id": "event-1", "line": 8.5, "direction": "Under",
        "projection": 7.0, "confidence": 58.1, "auto_projected": True,
        "calibration_presentation": {"status": "CALIBRATED", "sample_size": 25,
                                     "calibrated_probability": 63.2},
    }
    return {"as_of": now.isoformat(), "recommendation_snapshot_id": "today-123",
            "platform": "PrizePicks", "sport": "NBA",
            "top_opportunities": [
                {**offer, "player": "Player A", "team": "ATL", "provider_offer_id": "a"},
                {**offer, "player": "Player B", "team": "DEN", "provider_offer_id": "b"},
            ]}


def test_exact_offer_only_and_explicit_opposite(briefing):
    raw = {**briefing["top_opportunities"][0], "direction": "", "projection": 9.1}
    picks = shared_picks(briefing)
    assert align_offers([raw], picks, "Both")[0]["confidence"] == 63.2
    for field, value in (("line", 9.5), ("provider_event_id", "other"), ("player", "Other"),
                         ("line_offer_type", "goblin"), ("provider_offer_id", "other")):
        different = {**raw, field: value}
        assert align_offers([different], picks, "Both") == [different]
    opposite = align_offers([raw], picks, "Over")[0]
    assert (opposite["direction"], opposite["preferred_direction"]) == ("Over", "Under")
    assert not align_offers([{**raw, "allowed_directions": ["Under"]}], picks, "Over")
    assert not shared_picks(briefing, now=datetime.now(UTC) + timedelta(minutes=31))
    assert not shared_picks({**briefing, "cache": {"stale": True}})


@pytest.fixture
def provider_board(briefing, monkeypatch):
    import web.app as web

    rows = briefing["top_opportunities"]
    board = [{**row, "projection": 9.1, "direction": ""} for row in rows]
    board.append({**board[0], "player": "Player C", "provider_offer_id": "c", "projection": 8.6})
    monkeypatch.setattr(web, "_cached_daily_briefing_payload", lambda *a, **kw: {})
    monkeypatch.setattr(web, "_generator_game_cached_props", lambda *a: board)
    monkeypatch.setattr(web, "_is_prop_on_entry_day", lambda row: True)
    monkeypatch.setattr(web.ModelRehabilitationRepository, "get_snapshot",
                        lambda key: {"daily_briefing": briefing} if key == "today-123" else None)
    monkeypatch.setattr(web, "_source_context", lambda *a, **kw: {"signals": [], "source_score": 0})
    monkeypatch.setattr(web, "_end_to_end_prop_eligibility",
                        lambda row: {"eligible": False, "provider": "", "reasons": ["Test offer"]})
    return briefing


def test_generator_and_builder_match_today(provider_board):
    import web.app as web
    from web.routers.entries import analyze_entry
    from web.routers.recommendations import entry_suggestions

    result = entry_suggestions("NBA", "PrizePicks", 2, briefing_id="today-123", stat="Rebounds")
    card = next(c for c in result["suggestions"] if {p["player"] for p in c["entry"]["props"]} == {"Player A", "Player B"})
    legs = card["entry"]["props"]
    assert not card["release_status"]["ok"]
    payload = web.EntryPayload.model_validate({"entry_mode": "paper", "props": [
        {**leg, "confidence": 99} for leg in legs
    ]})
    analyzed = analyze_entry(payload)["entry"]["props"]
    for row in [*legs, *analyzed]:
        assert (row["direction"], row["line"], row["projection"], row["confidence"]) == ("Under", 8.5, 7.0, 63.2)
        assert row["recommendation_snapshot_id"] == "today-123"
        feedback = row["forecast_snapshot"]["line_feedback"]
        assert feedback["shared"] and feedback["adjustment"] == 0
    payload.props[0].line = 9.5
    edited = web._entry_from_payload(payload, hydrate_provider=False).props[0]
    assert not (edited.forecast_snapshot or {}).get("shared_pick")


def test_review_recalculates_generator_feedback_without_trusting_client(provider_board, monkeypatch):
    import web.app as web

    monkeypatch.setattr(web, "settled_feedback_entries", lambda: [])
    monkeypatch.setattr(web, "feedback_adjustment", lambda *_: -3.5)
    row = {**provider_board["top_opportunities"][0], "forecast_snapshot": {"line_feedback": {"adjustment": 99}}}
    payload = web.EntryPayload.model_validate({"entry_mode": "paper", "props": [row, {**row, "player": "Player B"}]})
    reviewed = web._entry_from_payload(payload, hydrate_provider=False)
    for prop in reviewed.props:
        feedback = prop.forecast_snapshot["line_feedback"]
        assert feedback["adjustment"] == -3.5
        assert prop.confidence == round(feedback["before"] - 3.5, 2)
        assert feedback["line_type"] == "standard"


@pytest.mark.skipif(not os.environ.get("EDGEIQ_BROWSER_CHECK"), reason="Opt-in Chromium check")
def test_browser_alignment(provider_board):
    import mimetypes
    from pathlib import Path
    from urllib.parse import parse_qs, urlsplit

    from playwright.sync_api import sync_playwright

    import web.app as web
    from web.routers.entries import analyze_entry
    from web.routers.recommendations import entry_suggestions

    static = Path(web.__file__).parent / "static"
    requests = []

    def serve(route):
        request = route.request
        url = urlsplit(request.url)
        if url.path == "/" or url.path.startswith("/static/"):
            path = static / (url.path.removeprefix("/static/") if url.path != "/" else "index.html")
            if path.is_file():
                return route.fulfill(body=path.read_bytes(), content_type=mimetypes.guess_type(path)[0])
        if url.path == "/api/entries/suggestions":
            query = parse_qs(url.query)
            assert query["briefing_id"] == ["today-123"]
            requests.append("generate")
            return route.fulfill(json=entry_suggestions("NBA", "PrizePicks", 2,
                                                        briefing_id=query["briefing_id"][0]))
        if url.path == "/api/entries/analyze":
            requests.append("analyze")
            return route.fulfill(json=analyze_entry(web.EntryPayload.model_validate(request.post_data_json)))
        if request.method != "GET" and url.path.startswith("/api/entries/"):
            requests.append("unexpected write")
        return route.fulfill(json={})

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(service_workers="block")
        page.route("**/*", serve)
        page.goto("http://127.0.0.1:8007/")
        page.evaluate("""data => {
            state.dailyBriefing = data;
            renderDailyBriefing(data);
            document.querySelector('#prizepicks-generator-sport').value = 'NBA';
            document.querySelector('#prizepicks-generator-legs').value = '2';
            document.querySelector('#generate-prizepicks').click();
        }""", provider_board)
        button = page.locator("[data-load-provider-suggestion]").first
        button.wait_for(state="attached", timeout=5000)
        button.evaluate("el => el.click()")
        page.evaluate("() => analyzeEntry()")
        log = page.locator("#recommendation-comparison-rows").text_content()
        print(log)
        assert requests == ["generate", "analyze"]
        page.locator("#recommendation-comparison-log").evaluate("el => el.open = true")
        matched = page.locator("#recommendation-comparison-rows > div").filter(has_text="Player A").text_content()
        assert "Rebounds 8.5" in matched and "Match" in matched
        for screen in ("Today", "Best Entries", "Entry Builder"):
            assert f"{screen} · Under · Projection 7 · 63.2% confidence" in matched
        assert "Different readings" not in log
        browser.close()
