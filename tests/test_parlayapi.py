from datetime import UTC, datetime, timezone

import pytest

from data.providers import parlayapi
from web.application.recommendation_service import _generator_line_allowed

NOW = datetime(2026, 12, 30, 23, tzinfo=UTC)
OFFER = dict(league="NBA", player="Ausar Thompson", stat="Assists", line=3.5,
             game="NOP @ DET", game_time="2026-12-30T19:00:00-05:00", odds_type="goblin")
QUOTE = dict(bookmaker="prizepicks", sport_key="basketball_nba", period="FULL",
             player="Ausar Thompson", market="Assists", line=3.5, odds_type="goblin",
             home_team="Detroit Pistons", away_team="New Orleans Pelicans",
             commence_time="2026-12-31T00:08:00Z", last_update="2026-12-30T22:59:00Z",
             allowed_sides=["over"], over_price=100, under_price=-100,
             source_probability_over=0.8045, payout_multiplier=3)


def test_checks_only_market_terms():
    row = parlayapi.cross_check([OFFER], [QUOTE], "NBA", now=NOW)[0]
    assert row["parlayapi_check"] == "matched"
    assert row["allowed_directions"] == ["Over"]
    assert row["direction"] == "Over"
    assert not row.keys() & {"payout_multiplier", "over_price", "under_price", "source_probability_over"}
    assert "allowed_directions" not in OFFER


@pytest.mark.parametrize("change", [
    {"line": 4.5}, {"period": "Q1"}, {"bookmaker": "underdog"}, {"market": "Points"},
    {"home_team": "Boston Celtics"}, {"last_update": "2026-12-30T22:30:00Z"},
    {"commence_time": "2026-12-31T02:00:00Z"}, {"allowed_sides": None},
])
def test_does_not_infer_missing_or_stale_terms(change):
    assert parlayapi.cross_check([OFFER], [{**QUOTE, **change}], "NBA", now=NOW) == [OFFER]


def test_conflict_blocks_card_and_ambiguous_matches_are_not_verified():
    row = parlayapi.cross_check([OFFER], [{**QUOTE, "odds_type": "standard"}], "NBA", now=NOW)[0]
    assert row["parlayapi_check"] == "conflict"
    assert not _generator_line_allowed(row, "goblin")
    assert parlayapi.cross_check([OFFER], [QUOTE, QUOTE], "NBA", now=NOW) == [OFFER]


def test_no_key_no_request(monkeypatch):
    monkeypatch.delenv("PARLAY_API_KEY", raising=False)
    monkeypatch.setattr(parlayapi, "get_json", lambda *args, **kw: pytest.fail("unexpected request"))
    assert parlayapi.verify_offers([OFFER], "NBA") == [OFFER]
