from web.application.recommendation_service import (
    _generate_entry_suggestions,
    builder_offers_payload,
    entry_suggestions_payload,
    generator_games_payload,
    trending_props_payload,
)


def test_builder_offers_are_exact_player_current_full_game_markets() -> None:
    base = {"platform": "PrizePicks", "league": "NBA", "player": "Jose Alvarado",
            "game": "NOP @ GSW", "game_time": "2026-11-10T23:00:00Z", "stat": "Points",
            "line": 8.5, "direction": "Over", "line_offer_type": "standard"}
    rows = [base, dict(base), {**base, "line": 6.5, "line_offer_type": "goblin"},
            {**base, "player": "Other Player"}, {**base, "game": ""},
            {**base, "league": "NFL"}, {**base, "platform": "Underdog"},
            {**base, "stat": "Untracked Stat"}]
    result = builder_offers_payload("NBA", "PrizePicks", "José Alvarado", fetch_props=lambda *args: rows)
    assert result["count"] == 2
    assert [offer["line"] for offer in result["offers"]] == [8.5, 6.5]
    assert "confirm availability" in result["message"]


def test_builder_offers_accept_draftkings_provider_alias() -> None:
    offer = {"platform": "DraftKings", "league": "NBA", "player": "Test Guard",
             "game": "NOP @ GSW", "game_time": "2026-11-10T23:00:00Z", "stat": "Points", "line": 8.5}
    result = builder_offers_payload("NBA", "DraftKings Pick6", "Test Guard", fetch_props=lambda *args: [offer])
    assert result["count"] == 1
    assert result["offers"][0]["platform"] == "DraftKings Pick6"


def test_generator_shortlist_keeps_distinct_players_ahead_of_repeat_markets() -> None:
    props = [
        {"player": "Popular Player", "source_score": 100 - index, "stat": f"Stat {index}"}
        for index in range(45)
    ] + [{"player": "Another Player", "source_score": 1, "stat": "Points"}]
    observed = []
    _generate_entry_suggestions(
        [("PrizePicks", props)], "NBA", 2,
        lambda rows, *args, **kwargs: observed.extend(rows) or [], set(),
    )
    assert {row["player"] for row in observed} == {"Popular Player", "Another Player"}
    assert len(observed) == 40


def test_generator_games_lists_only_same_day_identifiable_provider_matchups() -> None:
    props = [
        {"league": "WNBA", "game": "Aces vs Storm", "game_time": "2026-10-15T23:00:00Z", "player": "A"},
        {"league": "WNBA", "game": "Storm @ Aces", "game_time": "2026-10-15T23:00:00Z", "player": "B"},
        {"league": "WNBA", "game": "Fever vs Liberty", "game_time": "2026-10-15T23:00:00Z", "player": "C"},
        {"league": "WNBA", "game": "Fever", "game_time": "2026-10-15T23:00:00Z", "player": "D"},
    ]
    props[0].update(stat="Points", line=10.5)
    result = generator_games_payload(
        "WNBA", "PrizePicks",
        fetch_props=lambda *args: props,
        props_by_platform=lambda platform, rows: [(object(), rows[:3])],
    )
    assert {game["key"] for game in result["games"]} == {"WNBA|ACES@STORM", "WNBA|FEVER@LIBERTY"}
    assert sum(game["prop_count"] for game in result["games"]) == 3
    assert result["coverage"] == {"supported_offers": 1, "unique_players": 1}
    assert result["unsupported_listed_offer_count"] == 2
    assert result["games"][0]["supported_player_count"] == 1
    assert {game["key"]: game["player_count"] for game in result["games"]} == {
        "WNBA|ACES@STORM": 2, "WNBA|FEVER@LIBERTY": 1,
    }


def test_stat_filter_keeps_game_counts_and_suggestions_on_the_same_market() -> None:
    base = {"platform": "PrizePicks", "league": "NBA", "game": "LAL @ DEN",
            "game_time": "2026-12-17T23:00:00Z", "line": 20.5}
    props = [
        {**base, "player": "A", "stat": "PRA"},
        {**base, "player": "B", "stat": "Points + Rebounds + Assists"},
        {**base, "player": "C", "stat": "Points", "game": "ATL @ BOS"},
    ]

    def fetch(*_args):
        return props

    def group(_platform, rows):
        return [("PrizePicks", rows)] if rows else []

    games = generator_games_payload("NBA", "PrizePicks", fetch_props=fetch, props_by_platform=group, stat="PRA")
    assert [game["key"] for game in games["games"]] == ["NBA|DEN@LAL"]
    assert games["coverage"] == {"supported_offers": 2, "unique_players": 2}
    assert games["available_stats"] == ["Points", "Points + Rebounds + Assists"]
    assert games["unlisted_offer_count"] == 0

    def suggest(rows, *_args, **_kwargs):
        return [{"entry": {"props": rows}}]

    kwargs = dict(canonical_platform=lambda value: value, entry_platforms={"PrizePicks"},
                  cached_briefing=lambda *_args: {}, fetch_props=fetch, props_by_platform=group,
                  mixed_risk=lambda *_args: [], suggest=suggest, serialize_suggestion=lambda value: value)
    result = entry_suggestions_payload("NBA", "PrizePicks", 2, stat="PRA", **kwargs)
    assert result["stat_filter"] == "Points + Rebounds + Assists"
    assert [row["player"] for row in result["suggestions"][0]["entry"]["props"]] == ["A", "B"]
    missing = entry_suggestions_payload("NBA", "PrizePicks", 2, stat="Assists", **kwargs)
    assert missing["suggestions"] == [] and missing["mode"] == "stat_unavailable"


def test_prizepicks_points_generator_keeps_standard_lines_with_adjusted_prices() -> None:
    base = {"platform": "PrizePicks", "league": "NBA", "game": "IND @ LAC",
            "game_time": "2026-12-21T03:00:00Z", "line": 20.5, "stat": "Points",
            "line_offer_type": "standard", "adjusted_odds": True, "adjusted_line": False}
    props = [
        {**base, "player": "A", "projection_id": "1"},
        {**base, "player": "B", "projection_id": "2"},
        {**base, "player": "C", "projection_id": "3", "line_offer_type": "goblin", "adjusted_line": True},
        {**base, "player": "D", "projection_id": "4", "is_promo": True},
        {**base, "player": "E", "projection_id": "5", "stat": "PRA"},
    ]

    def group(platform, rows):
        return [(platform, rows)] if rows else []

    games = generator_games_payload(
        "NBA", "PrizePicks", fetch_props=lambda *_: props, props_by_platform=group, line_mode="standard", stat="Points",
    )
    assert games["coverage"] == {"supported_offers": 2, "unique_players": 2}
    result = entry_suggestions_payload(
        "NBA", "PrizePicks", 2, stat="Points", canonical_platform=lambda value: value,
        entry_platforms={"PrizePicks"}, cached_briefing=lambda *_: {},
        fetch_props=lambda *_: props, props_by_platform=group, mixed_risk=lambda *_: [],
        suggest=lambda rows, *_a, **_kw: [{"entry": {"props": rows}, "release_status": {"ok": True}}],
        serialize_suggestion=lambda value: value,
    )
    card, = result["suggestions"]
    assert [row["player"] for row in card["entry"]["props"]] == ["A", "B"]
    assert card["action"] == "Track on Paper"
    assert not card["release_status"]["ok"]


def test_generator_ranks_after_review_and_keeps_ties_stable():
    rows = [{"platform": "PrizePicks", "league": "NBA", "stat": "Points", "line": 12.5, "player": name}
            for name in "ABCDE"]
    def review(i):
        return {"rank": i + 1, "ranking_score": 100 - i, "score": [40, 80, 80, 99][i],
                "review_status": "unavailable" if i == 3 else "complete",
                "entry": {"props": rows[i:i + 2]}}

    result = entry_suggestions_payload(
        "NBA", "PrizePicks", 2, canonical_platform=lambda value: value, entry_platforms={"PrizePicks"},
        cached_briefing=lambda *_: {}, fetch_props=lambda *_: rows,
        props_by_platform=lambda _, props: [("PrizePicks", props)],
        mixed_risk=lambda *_: [], suggest=lambda *a, **kw: list(range(4)), serialize_suggestion=review,
    )
    cards = result["suggestions"]
    assert [card["rank"] for card in cards] == [1, 2, 3, 4]
    assert [card["entry"]["props"][0]["player"] for card in cards] == list("BCAD")


def test_generator_counts_unique_players_on_cards_that_clear_completed_review() -> None:
    props = [
        {"platform": "PrizePicks", "league": "NBA", "game": "ATL @ DEN",
         "game_time": "2026-12-17T23:00:00Z", "line": 5.5, "stat": "Rebounds", "player": player}
        for player in ("A", "B", "C", "D")
    ]

    def suggest(rows, *_args, **kwargs):
        kwargs["qualifying_players"].update(row["player"] for row in rows)
        a, b, c, d = [{**row, "confidence": 50} for row in rows]
        return [
            {"review_status": "complete", "entry": {"props": [a, b]}},
            {"review_status": "complete", "entry": {"props": [b, a]}},
            {"review_status": "complete", "entry": {"props": [a, {**c, "confidence": 49}]}},
            {"review_status": "unavailable", "entry": {"props": [a, d]}},
        ]

    def generate(minimum):
        return entry_suggestions_payload(
            "NBA", "PrizePicks", 2, stat="Rebounds", game_key="NBA|ATL@DEN",
            min_leg_confidence=minimum, canonical_platform=lambda value: value,
            entry_platforms={"PrizePicks"}, cached_briefing=lambda *_: {},
            fetch_props=lambda *_: props, props_by_platform=lambda _, rows: [("PrizePicks", rows)],
            mixed_risk=lambda *_: [], suggest=suggest, serialize_suggestion=lambda value: value,
        )

    at_fifty = generate(50)
    assert at_fifty["qualifying_players"] == 4
    assert at_fifty["reviewed_qualifying_players"] == 2
    assert all(prop["confidence"] >= 50 for card in at_fifty["suggestions"] for prop in card["entry"]["props"])

    at_fifty_five = generate(55)
    assert at_fifty_five["qualifying_players"] == 4
    assert at_fifty_five["reviewed_qualifying_players"] == 0
    assert at_fifty_five["suggestions"] == []


def test_generator_game_and_direction_filter_reach_only_selected_candidates() -> None:
    props = [
        {"platform": "PrizePicks", "league": "WNBA", "game": game,
         "game_time": "2026-10-15T23:00:00Z", "player": player, "stat": "Points", "line": 10.5}
        for game, player in (("Aces vs Storm", "A"), ("Aces vs Storm", "B"),
                             ("Fever vs Liberty", "C"), ("Fever vs Liberty", "D"),
                             ("Dream vs Mystics", "E"))
    ]
    calls = []

    def suggest(rows, *args, **kwargs):
        calls.append((rows, kwargs))
        return []

    kwargs = {
        "canonical_platform": lambda value: value,
        "entry_platforms": {"PrizePicks"},
        "cached_briefing": lambda *args: {},
        "fetch_props": lambda *args: props,
        "props_by_platform": lambda platform, rows: [(object(), rows)] if rows else [],
        "mixed_risk": lambda *args: [],
        "suggest": suggest,
        "serialize_suggestion": lambda value: value,
    }
    result = entry_suggestions_payload(
        "WNBA", "PrizePicks", 2, game_key="WNBA|ACES@STORM", direction_filter="Under", **kwargs,
    )
    assert result["game_key"] == "WNBA|ACES@STORM"
    assert [row["player"] for row in calls[0][0]] == ["A", "B"]
    assert calls[0][1]["direction_filter"] == "Under"
    calls.clear()
    mixed = entry_suggestions_payload(
        "WNBA", "PrizePicks", 2,
        game_key="WNBA|ACES@STORM,WNBA|FEVER@LIBERTY", direction_filter="Over", **kwargs,
    )
    assert mixed["game_keys"] == ["WNBA|ACES@STORM", "WNBA|FEVER@LIBERTY"]
    assert [row["player"] for row in calls[0][0]] == ["A", "B", "C", "D"]
    calls.clear()
    stale = entry_suggestions_payload(
        "WNBA", "PrizePicks", 2, game_key="WNBA|UNKNOWN@TEAM", direction_filter="Over", **kwargs,
    )
    assert stale["suggestions"] == []
    assert calls == []
    props[0]["odds_type"] = "goblin"
    props[1]["odds_type"] = "demon"
    entry_suggestions_payload("WNBA", "PrizePicks", 2, line_mode="mixed", **kwargs)
    assert {row["odds_type"] for row in calls[0][0]} == {"goblin", "demon"}
    assert calls[0][1]["line_mode"] == "mixed"


def test_selected_game_uses_full_board_even_when_briefing_has_enough_players() -> None:
    game = "Aces vs Storm"
    briefing = [
        {"platform": "PrizePicks", "sport": "WNBA", "game": game,
         "game_time": "2026-10-15T23:00:00Z", "player": player, "stat": "Points", "line": 10.5}
        for player in ("A", "B")
    ]
    board = briefing + [
        {**briefing[0], "player": player, "stat": "Rebounds", "line": 5.5}
        for player in ("C", "D")
    ]
    calls = []
    result = entry_suggestions_payload(
        "WNBA", "PrizePicks", 2, game_key="WNBA|ACES@STORM",
        canonical_platform=lambda value: value,
        entry_platforms={"PrizePicks"},
        cached_briefing=lambda *args: {"cache": {"stale": False}, "top_opportunities": briefing},
        fetch_props=lambda *args: board,
        props_by_platform=lambda platform, rows: [(platform, rows)] if rows else [],
        mixed_risk=lambda *args: [],
        suggest=lambda rows, *args, **kwargs: calls.append(rows) or [],
        serialize_suggestion=lambda value: value,
    )
    assert {row["player"] for row in calls[0]} == {"A", "B", "C", "D"}
    assert result["available_players"] == 4
    assert result["performance"]["source"] == "live_provider_board"


def test_gaming_markets_are_visible_but_not_graded_as_paid_recommendations() -> None:
    result = trending_props_payload(
        "PrizePicks",
        "CS2",
        15,
        fetch_props=lambda *args: [{
            "platform": "PrizePicks",
            "player": "device",
            "league": "CS2",
            "stat": "MAPS 1-2 Kills",
            "line": 27.5,
            "game": "Astralis vs Liquid",
            "game_time": "2026-08-24T18:00:00Z",
            "trending_count": 5000,
            "research_only": True,
        }],
        analyze_prop=lambda prop: (_ for _ in ()).throw(AssertionError("research rows must not be modeled")),
        end_to_end_eligibility=lambda prop: {
            "eligible": False,
            "reasons": ["verified esports results source is not connected"],
        },
    )

    assert result["mode"] == "provider_market_research"
    assert result["research_only"] is True
    assert result["props"][0]["player"] == "device"
    assert result["props"][0]["forecast_paid_eligible"] is False
    assert result["props"][0]["end_to_end_confirmed"] is False


def test_gaming_entry_generator_prevents_unsettleable_cards() -> None:
    result = entry_suggestions_payload(
        "CS2",
        "Underdog",
        3,
        canonical_platform=lambda value: value,
        entry_platforms={"PrizePicks", "Underdog"},
        cached_briefing=lambda *args: (_ for _ in ()).throw(AssertionError("briefing should not run")),
        fetch_props=lambda *args: (_ for _ in ()).throw(AssertionError("provider generator should not run")),
        props_by_platform=lambda *args: [],
        mixed_risk=lambda *args: [],
        suggest=lambda *args, **kwargs: [],
        serialize_suggestion=lambda value: value,
    )

    assert result["suggestions"] == []
    assert result["mode"] == "esports_research_only"
    assert "preventing stuck entries" in result["message"]


def test_entry_generator_uses_fresh_all_sports_snapshot_when_sport_snapshot_is_empty() -> None:
    calls = []
    props = [
        {"platform": "PrizePicks", "player": player, "sport": "NBA", "stat": "Points", "line": 10.5}
        for player in ("A", "B", "C")
    ]

    result = entry_suggestions_payload(
        "NBA", "PrizePicks", 3,
        canonical_platform=lambda value: value,
        entry_platforms={"PrizePicks"},
        cached_briefing=lambda platform, sport: (
            calls.append(sport) or {"cache": {"stale": False}, "top_opportunities": props if sport is None else []}
        ),
        fetch_props=lambda *args: (_ for _ in ()).throw(AssertionError("fresh snapshot should suffice")),
        props_by_platform=lambda platform, rows: [(platform, rows)] if rows else [],
        mixed_risk=lambda *args: [],
        suggest=lambda rows, *args, **kwargs: [
            {"entry": {"props": rows}, "grade": "B"}
        ],
        serialize_suggestion=lambda value: value,
    )

    assert calls == ["NBA", None]
    assert len(result["suggestions"]) == 1
    assert len(result["suggestions"][0]["entry"]["props"]) == 3
    assert result["performance"]["source"] == "daily_briefing_snapshot"


def test_sleeper_generator_explains_missing_pickem_feed(monkeypatch) -> None:
    monkeypatch.delenv("EDGEIQ_SLEEPER_PROPS_URL", raising=False)
    monkeypatch.delenv("EDGEIQ_SLEEPER_PROPS_FILE", raising=False)
    monkeypatch.delenv("EDGEIQ_SLEEPER_APIFY_ENABLED", raising=False)
    result = entry_suggestions_payload(
        "NFL", "Sleeper", 3,
        canonical_platform=lambda value: value,
        entry_platforms={"PrizePicks", "Underdog", "Sleeper"},
        cached_briefing=lambda *args: {},
        fetch_props=lambda *args: [],
        props_by_platform=lambda *args: [],
        mixed_risk=lambda *args: [],
        suggest=lambda *args, **kwargs: [],
        serialize_suggestion=lambda value: value,
    )

    assert result["suggestions"] == []
    assert result["mode"] == "sleeper_feed_unavailable"
    assert "not current Pick'em lines" in result["message"]


def test_entry_generator_reuses_identical_short_lived_result() -> None:
    calls = {"suggest": 0}
    props = [
        {"platform": "PrizePicks", "player": "A", "stat": "Points", "line": 10.5, "direction": "Over"},
        {"platform": "PrizePicks", "player": "B", "stat": "Rebounds", "line": 5.5, "direction": "Over"},
    ]

    def suggest(*args, **kwargs):
        calls["suggest"] += 1
        return []

    kwargs = {
        "canonical_platform": lambda value: value,
        "entry_platforms": {"PrizePicks"},
        "cached_briefing": lambda *args: {},
        "fetch_props": lambda *args: props,
        "props_by_platform": lambda platform, rows: [(object(), rows)],
        "mixed_risk": lambda *args: [],
        "suggest": suggest,
        "serialize_suggestion": lambda value: value,
    }
    first = entry_suggestions_payload("WNBA", "PrizePicks", 2, **kwargs)
    second = entry_suggestions_payload("WNBA", "PrizePicks", 2, **kwargs)

    assert calls["suggest"] == 1
    assert first["performance"]["cache_hit"] is False
    assert second["performance"]["cache_hit"] is True


def test_entry_generator_prefers_fresh_briefing_snapshot() -> None:
    calls = {"fetch": 0}
    briefing_props = [
        {
            "platform": "PrizePicks", "player": player, "sport": "WNBA",
            "stat": "Points", "line": 10.5 + index, "direction": "Over", "projection": 12.0 + index,
        }
        for index, player in enumerate(("A", "B", "C"))
    ]

    def fetch(*args):
        calls["fetch"] += 1
        return []

    result = entry_suggestions_payload(
        "WNBA", "PrizePicks", 3,
        canonical_platform=lambda value: value,
        entry_platforms={"PrizePicks"},
        cached_briefing=lambda *args: {
            "platform": "PrizePicks",
            "cache": {"stale": False},
            "top_opportunities": briefing_props,
        },
        fetch_props=fetch,
        props_by_platform=lambda platform, rows: [(object(), rows)],
        mixed_risk=lambda *args: [],
        suggest=lambda *args, **kwargs: [object()],
        serialize_suggestion=lambda value: {"entry": {"props": []}},
    )

    assert calls["fetch"] == 0
    assert result["performance"]["source"] == "daily_briefing_snapshot"


def test_entry_generator_broadens_a_briefing_that_can_build_only_one_distinct_card():
    board = [
        {"platform": "PrizePicks", "player": f"Player {i}", "sport": "NBA", "stat": "Points", "line": 10.5}
        for i in range(12)
    ]
    seen = []

    def suggest(rows, *args, **kwargs):
        seen.append((len(rows), kwargs["candidate_pool_limit"]))
        return [{"entry": {"props": rows[:3]}}, {"entry": {"props": rows[3:6]}}]

    result = entry_suggestions_payload(
        "NBA", "PrizePicks", 3, canonical_platform=lambda value: value,
        entry_platforms={"PrizePicks"}, cached_briefing=lambda *args: {"top_opportunities": board[:3]},
        fetch_props=lambda *args: board, props_by_platform=lambda platform, rows: [(platform, rows)],
        mixed_risk=lambda *args: [], suggest=suggest, serialize_suggestion=lambda value: value,
        prefer_broad_pool=True,
    )
    assert seen == [(12, 15)]
    assert result["diversification"]["unique_players"] == 6
    assert result["diversification"]["reused_props"] == 0


def test_entry_generator_retries_live_board_when_briefing_cannot_build_card() -> None:
    calls = {"fetch": 0, "suggest": 0}
    briefing_props = [
        {"platform": "PrizePicks", "player": player, "sport": "WNBA", "stat": "Points", "line": 10.5}
        for player in ("A", "B", "C")
    ]

    def fetch(*args):
        calls["fetch"] += 1
        return [{**row, "projection": 12.0} for row in briefing_props]

    def suggest(*args, **kwargs):
        calls["suggest"] += 1
        return [] if calls["suggest"] == 1 else [object()]

    result = entry_suggestions_payload(
        "WNBA", "PrizePicks", 3,
        canonical_platform=lambda value: value,
        entry_platforms={"PrizePicks"},
        cached_briefing=lambda *args: {
            "platform": "PrizePicks", "cache": {"stale": False},
            "top_opportunities": briefing_props,
        },
        fetch_props=fetch,
        props_by_platform=lambda platform, rows: [(object(), rows)],
        mixed_risk=lambda *args: [],
        suggest=suggest,
        serialize_suggestion=lambda value: {"entry": {"props": []}},
    )

    assert calls == {"fetch": 1, "suggest": 2}
    assert result["performance"]["source"] == "live_provider_fallback"


def test_entry_generator_falls_back_when_briefing_has_too_few_players() -> None:
    calls = {"fetch": 0}

    def fetch(*args):
        calls["fetch"] += 1
        return [
            {"platform": "PrizePicks", "player": player, "stat": "Points", "line": 10.5, "direction": "Over"}
            for player in ("A", "B", "C")
        ]

    result = entry_suggestions_payload(
        "WNBA", "PrizePicks", 3,
        canonical_platform=lambda value: value,
        entry_platforms={"PrizePicks"},
        cached_briefing=lambda *args: {
            "platform": "PrizePicks", "cache": {"stale": False},
            "top_opportunities": [{"platform": "PrizePicks", "player": "A", "sport": "WNBA", "stat": "Points", "line": 10.5}],
        },
        fetch_props=fetch,
        props_by_platform=lambda platform, rows: [(object(), rows)],
        mixed_risk=lambda *args: [],
        suggest=lambda *args, **kwargs: [],
        serialize_suggestion=lambda value: value,
    )

    assert calls["fetch"] == 1
    assert result["performance"]["source"] == "live_provider_board"


def test_entry_generator_preserves_partial_briefing_when_live_cache_is_empty() -> None:
    briefing_props = [
        {"platform": "PrizePicks", "player": player, "sport": "NBA", "stat": "Points", "line": 10.5}
        for player in ("A", "B")
    ]
    calls = {"fetch": 0}

    def fetch(*_args):
        calls["fetch"] += 1
        return []

    result = entry_suggestions_payload(
        "NBA", "PrizePicks", 3,
        canonical_platform=lambda value: value,
        entry_platforms={"PrizePicks"},
        cached_briefing=lambda *_args: {
            "platform": "PrizePicks", "cache": {"stale": False},
            "top_opportunities": briefing_props,
        },
        fetch_props=fetch,
        props_by_platform=lambda platform, rows: [(platform, rows)] if rows else [],
        mixed_risk=lambda *_args: [],
        suggest=lambda *_args, **_kwargs: [],
        serialize_suggestion=lambda value: value,
    )

    assert result["suggestions"] == []
    assert result["available_players"] == 2
    assert "Only 2 distinct players" in result["message"]
    assert result["performance"]["source"] == "daily_briefing_snapshot"
    assert calls["fetch"] == 1
