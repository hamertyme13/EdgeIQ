from dataclasses import replace

import analytics.entry_suggestions as suggestions_module
from analytics.entry_suggestions import prop_exposure_key, suggest_entries
from models.platform import Platform
from services.offer_snapshot import offer_fingerprint


def test_exhaustive_pairs_keep_all_eligible_markets_without_duplicate_players():
    rows = [{"player": f"Player {i}", "team": f"T{i}", "league": "NBA", "stat": "Points",
             "line": 10.5, "projection": 13, "direction": "Over"} for i in range(60)]
    rows.extend([{**rows[0], "stat": "Assists"}, rows[0].copy(),
                 {**rows[1], "stat": "Rebounds", "allowed_directions": ["Under"]}])
    cards = suggest_entries(rows, "NBA", Platform.PRIZEPICKS, exhaustive_pairs=True)
    assert len(cards) == 60 * 59 // 2 + 59
    assert all(len({prop.player.name for prop in card.entry.props}) == 2 for card in cards)


def test_minimum_leg_confidence_uses_feedback_adjusted_probability(monkeypatch):
    original = suggestions_module._props_from_feed
    monkeypatch.setattr(suggestions_module, "_props_from_feed", lambda row, *args, **kwargs: [
        replace(prop, confidence=row["confidence"]) for prop in original(row, *args, **kwargs)
    ])
    monkeypatch.setattr(suggestions_module, "settled_feedback_entries", lambda: [])
    monkeypatch.setattr(suggestions_module, "feedback_adjustment", lambda confidence, *_: -3 if confidence == 62 else 0)
    rows = [{"player": f"Player {i}", "team": f"T{i}", "league": "NBA", "stat": "Points",
             "line": 10.5, "projection": 13, "direction": "Over", "confidence": confidence}
            for i, confidence in enumerate([70, 65, 62])]
    qualifying_players = set()
    assert not suggest_entries(rows, "NBA", Platform.PRIZEPICKS, leg_count=3,
                               apply_feedback=True, min_leg_confidence=60, qualifying_players=qualifying_players)
    assert qualifying_players == {"player0", "player1"}
    cards = suggest_entries(rows, "NBA", Platform.PRIZEPICKS, leg_count=2,
                            apply_feedback=True, min_leg_confidence=60)
    assert cards and all(prop.confidence >= 60 for card in cards for prop in card.entry.props)


def test_prefilter_reaches_distinct_prizepicks_players_before_alternate_stats():
    rows = [
        {"player": "Star", "league": "WNBA", "stat": f"Stat {index}", "game": "A", "line": 10.5,
         "trending_count": 100 - index}
        for index in range(8)
    ] + [
        {"player": f"Player {index}", "league": "WNBA", "stat": "Points", "game": "B", "line": 10.5,
         "trending_count": 50 - index}
        for index in range(5)
    ]

    selected = suggestions_module._prefilter_raw_markets(rows, "WNBA", limit=6)

    assert len({row["player"] for row in selected}) == 6


def test_suggest_entries_returns_ranked_sport_specific_entries():
    raw_props = [
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 20.5, "trending_count": 100000},
        {"player": "B", "team": "BBB", "league": "WNBA", "stat": "Assists", "line": 7.5, "trending_count": 90000},
        {"player": "C", "team": "CCC", "league": "WNBA", "stat": "Rebounds", "line": 8.5, "trending_count": 80000},
        {"player": "D", "team": "DDD", "league": "NBA", "stat": "Points", "line": 24.5, "trending_count": 70000},
    ]

    suggestions = suggest_entries(raw_props, "WNBA", Platform.PRIZEPICKS, limit=5)

    assert [suggestion.rank for suggestion in suggestions] == [1, 2, 3]
    assert all(prop.player.sport == "WNBA" for suggestion in suggestions for prop in suggestion.entry.props)
    assert suggestions[0].score >= suggestions[-1].score


def test_generated_leg_preserves_exact_provider_offer_identity():
    from web.app import _serialize_prop

    raw = {
        "player": "Player A", "team": "AAA", "league": "WNBA", "stat": "Points",
        "line": 20.5, "projection": 23.0, "platform": "PrizePicks", "game": "AAA@BBB",
        "game_time": "2026-08-09T20:00:00Z", "provider_offer_id": "offer-123",
        "provider_player_id": "player-123", "provider_event_id": "event-123",
        "allowed_directions": ["Over"],
    }
    generated = suggestions_module._props_from_feed(raw, Platform.PRIZEPICKS)[0]

    assert offer_fingerprint(_serialize_prop(generated)) == offer_fingerprint(raw)


def test_revision_keeps_exact_offer_and_excludes_replaced_pick():
    rows = [
        {"player": name, "team": name, "league": "NBA", "stat": "Points",
         "line": 20.5, "projection": 23.0, "direction": "Over",
         "provider_offer_id": f"offer-{name}", "game_time": "2026-11-22T20:00:00Z"}
        for name in ("Alpha", "Bravo", "Charlie")
    ]
    key = suggestions_module.revision_pick_key
    converted = [suggestions_module._props_from_feed(row, Platform.PRIZEPICKS)[0] for row in rows]
    options = dict(locked_picks=(key(converted[0]),), replaced_picks=(key(converted[1]),), direction_filter="Over")
    cards = suggest_entries(rows, "NBA", Platform.PRIZEPICKS, **options)
    assert cards
    assert [key(prop) for prop in cards[0].entry.props] == [key(converted[0]), key(converted[2])]
    repriced = [{**rows[0], "line": 21.5}, *rows[1:]]
    assert suggest_entries(repriced, "NBA", Platform.PRIZEPICKS, **options) == []


def test_generated_leg_retains_existing_offer_snapshot_without_inventing_model_evidence():
    from web.app import _serialize_prop

    raw = {
        "player": "Player A", "team": "AAA", "league": "NBA", "stat": "Points",
        "line": 20.5, "projection": 23.0, "direction": "Over", "platform": "PrizePicks",
        "game": "AAA@BBB", "game_time": "2026-11-02T20:00:00Z",
        "provider_offer_id": "offer-123", "offer_snapshot_id": "captured-offer-123",
        "leg_recommendation_snapshot_id": "old-model-leg",
    }
    generated = _serialize_prop(suggestions_module._props_from_feed(raw, Platform.PRIZEPICKS)[0])

    assert generated["offer_snapshot_id"] == "captured-offer-123"
    assert generated["leg_recommendation_snapshot_id"] == ""
    assert _serialize_prop(suggestions_module._props_from_feed(
        {key: value for key, value in raw.items() if key != "offer_snapshot_id"}, Platform.PRIZEPICKS,
    )[0])["offer_snapshot_id"] == ""


def test_generated_leg_keeps_verifiable_market_receipt():
    from datetime import UTC, datetime, timedelta

    from services.market_baseline import capture_market_baseline
    from web.app import _serialize_prop

    now = datetime.now(UTC)
    game = now + timedelta(hours=2)
    raw = {
        "player": "Player A", "team": "AAA", "league": "WNBA", "stat": "Points",
        "line": 20.5, "projection": 23.0, "direction": "Over", "platform": "PrizePicks",
        "game": "AAA@BBB", "game_time": game.isoformat(),
        "decision_receipt": {"market_consensus": {
            "available": True, "source_type": "multi_book_no_vig", "stale": False,
            "book_count": 2, "timestamped_book_count": 2,
            "market_probability": 54.0, "line": 20.5, "direction": "Over",
            "oldest_update": (now - timedelta(minutes=5)).isoformat(),
            "last_update": (now - timedelta(minutes=3)).isoformat(),
            "event": {"event_id": "event-1", "commence_time": game.isoformat()},
        }},
    }
    generated = _serialize_prop(suggestions_module._props_from_feed(raw, Platform.PRIZEPICKS)[0])

    baseline, reason = capture_market_baseline(generated, now)
    assert reason == ""
    assert baseline["probability"] == 54.0


def test_suggest_entries_can_recommend_under_legs_without_explicit_projection():
    raw_props = [
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 20.5, "trending_count": 100000},
        {"player": "B", "team": "BBB", "league": "WNBA", "stat": "Assists", "line": 7.5, "trending_count": 90000},
        {"player": "C", "team": "CCC", "league": "WNBA", "stat": "Rebounds", "line": 8.5, "trending_count": 80000},
    ]

    suggestions = suggest_entries(raw_props, "WNBA", Platform.PRIZEPICKS, limit=3)

    directions = {prop.direction for suggestion in suggestions for prop in suggestion.entry.props}
    assert "Under" in directions


def test_suggest_entries_direction_filter_applies_to_every_leg():
    raw_props = [
        {"player": f"Over {index}", "team": f"O{index}", "league": "WNBA", "stat": "Points",
         "line": 10.5, "projection": 13.5, "direction": "Over"}
        for index in range(3)
    ] + [
        {"player": f"Under {index}", "team": f"U{index}", "league": "WNBA", "stat": "Points",
         "line": 20.5, "projection": 15.5, "direction": "Under"}
        for index in range(3)
    ]
    for direction in ("Over", "Under"):
        cards = suggest_entries(raw_props, "WNBA", Platform.PRIZEPICKS, leg_count=2, direction_filter=direction)
        assert cards
        assert all(prop.direction == direction for card in cards for prop in card.entry.props)


def test_suggest_entries_can_combine_selected_games_for_three_legs():
    raw_props = [
        {"player": player, "team": team, "league": "NCAAF", "stat": "Passing Yards",
         "line": 220.5, "projection": 260.5, "direction": "Over", "game": game}
        for player, team, game in (
            ("Player A", "AAA", "AAA vs BBB"), ("Player B", "BBB", "AAA vs BBB"),
            ("Player C", "CCC", "CCC vs DDD"), ("Player D", "DDD", "CCC vs DDD"),
        )
    ]
    cards = suggest_entries(raw_props, "NCAAF", Platform.PRIZEPICKS, leg_count=3, direction_filter="Over")
    assert cards
    assert all(len({prop.game for prop in card.entry.props}) == 2 for card in cards)


def test_suggest_entries_keeps_one_best_market_per_player():
    raw_props = [
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 20.5, "trending_count": 100000},
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Rebounds", "line": 9.5, "projection": 12.5, "trending_count": 90000},
        {"player": "B", "team": "BBB", "league": "WNBA", "stat": "Assists", "line": 7.5, "trending_count": 80000},
        {"player": "C", "team": "CCC", "league": "WNBA", "stat": "Points", "line": 14.5, "trending_count": 70000},
    ]

    suggestions = suggest_entries(raw_props, "WNBA", Platform.PRIZEPICKS, limit=5)

    assert suggestions
    assert all(
        len([prop.player.name for prop in suggestion.entry.props])
        == len({prop.player.name for prop in suggestion.entry.props})
        for suggestion in suggestions
    )
    assert {
        prop.stat.value
        for suggestion in suggestions
        for prop in suggestion.entry.props
        if prop.player.name == "A"
    } == {"Rebounds"}


def test_suggest_entries_can_build_three_leg_parlays():
    raw_props = [
        {"player": "A", "team": "AAA", "league": "MLB", "stat": "Hits", "line": 1.5, "trending_count": 100000},
        {"player": "B", "team": "BBB", "league": "MLB", "stat": "Runs", "line": 0.5, "trending_count": 90000},
        {"player": "C", "team": "CCC", "league": "MLB", "stat": "RBIs", "line": 0.5, "trending_count": 80000},
        {"player": "D", "team": "DDD", "league": "MLB", "stat": "Hits", "line": 1.5, "trending_count": 70000},
    ]

    suggestions = suggest_entries(raw_props, "MLB", Platform.PRIZEPICKS, limit=2, leg_count=3)

    assert [suggestion.rank for suggestion in suggestions] == [1, 2]
    assert all(len(suggestion.entry.props) == 3 for suggestion in suggestions)


def test_diversified_suggestions_avoid_repeating_props_when_quality_is_comparable():
    raw_props = [
        {
            "player": f"Player {index}",
            "team": f"T{index}",
            "league": "WNBA",
            "stat": "Points",
            "line": 10.5,
            "projection": 12.5,
        }
        for index in range(8)
    ]

    suggestions = suggest_entries(
        raw_props,
        "WNBA",
        Platform.PRIZEPICKS,
        limit=3,
        leg_count=2,
        diversify=True,
    )

    exposure_keys = [
        prop_exposure_key(prop)
        for suggestion in suggestions
        for prop in suggestion.entry.props
    ]
    assert len(suggestions) == 3
    assert len(exposure_keys) == len(set(exposure_keys)) == 6


def test_diversified_suggestions_avoid_recent_generation_props():
    raw_props = [
        {
            "player": f"Player {index}",
            "team": f"T{index}",
            "league": "WNBA",
            "stat": "Points",
            "line": 10.5,
            "projection": 12.5,
        }
        for index in range(8)
    ]
    initial = suggest_entries(raw_props, "WNBA", Platform.PRIZEPICKS, limit=1, leg_count=2)[0]
    avoid = {prop_exposure_key(prop) for prop in initial.entry.props}

    next_batch = suggest_entries(
        raw_props,
        "WNBA",
        Platform.PRIZEPICKS,
        limit=1,
        leg_count=2,
        diversify=True,
        avoid_prop_keys=avoid,
    )

    next_keys = {prop_exposure_key(prop) for prop in next_batch[0].entry.props}
    assert next_keys.isdisjoint(avoid)


def test_diversification_search_recovers_disjoint_cards_pruned_by_score_beam(monkeypatch):
    beam = suggestions_module._beam_combinations

    def narrow_initial_beam(candidates, leg_count, beam_width=1500, *, exposure_costs=None):
        return beam(candidates, leg_count, beam_width if exposure_costs else 1, exposure_costs=exposure_costs)

    monkeypatch.setattr(suggestions_module, "_beam_combinations", narrow_initial_beam)
    props = [
        {"player": f"Player {i}", "team": f"T{i}", "league": "WNBA",
         "stat": "Points", "line": 10.5, "projection": 12.5, "direction": "Over"}
        for i in range(12)
    ]
    cards = suggest_entries(props, "WNBA", Platform.PRIZEPICKS, leg_count=4, limit=3,
                            diversify=True, candidate_pool_limit=12)
    assert len(cards) == 3
    assert len({p.player.name for card in cards for p in card.entry.props}) == 12


def test_provider_backed_projection_scores_above_auto_projected_when_edge_matches():
    raw_props = [
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 20.5, "projection": 22.0, "trending_count": 100000},
        {"player": "B", "team": "BBB", "league": "WNBA", "stat": "Points", "line": 20.5, "projection": 22.0, "trending_count": 90000},
        {"player": "C", "team": "CCC", "league": "WNBA", "stat": "Points", "line": 20.5, "trending_count": 80000},
        {"player": "D", "team": "DDD", "league": "WNBA", "stat": "Points", "line": 20.5, "trending_count": 70000},
        {"player": "E", "team": "EEE", "league": "WNBA", "stat": "Points", "line": 20.5, "trending_count": 60000},
    ]

    suggestions = suggest_entries(raw_props, "WNBA", Platform.PRIZEPICKS, limit=1, leg_count=2)

    assert suggestions
    assert all(not prop.auto_projected for prop in suggestions[0].entry.props)
    assert all(prop.projection_source == "confirmed_provider" for prop in suggestions[0].entry.props)


def test_generated_projection_keeps_auto_projected_provenance():
    raw_props = [
        {
            "player": name,
            "team": name,
            "league": "WNBA",
            "stat": "Points",
            "line": 20.5,
            "projection": 22.0,
            "auto_projected": True,
            "projection_source": "line_model",
            "confirmation": True,
        }
        for name in ("A", "B")
    ]

    suggestion = suggest_entries(raw_props, "WNBA", Platform.PRIZEPICKS, limit=1, leg_count=2)[0]

    assert all(prop.auto_projected for prop in suggestion.entry.props)
    assert all(prop.projection_source == "line_model" for prop in suggestion.entry.props)


def test_adjusted_prizepicks_lines_do_not_create_opposite_side_free_edges():
    raw_props = [
        {
            "player": "A",
            "team": "AAA",
            "league": "WNBA",
            "stat": "Rebounds",
            "line": 15.5,
            "baseline_line": 9.0,
            "standard_line": 9.0,
            "line_offer_type": "demon",
            "adjusted_line": True,
            "is_premium_line": True,
            "trending_count": 100000,
        },
        {
            "player": "B",
            "team": "BBB",
            "league": "WNBA",
            "stat": "Assists",
            "line": 6.5,
            "baseline_line": 8.0,
            "standard_line": 8.0,
            "line_offer_type": "goblin",
            "adjusted_line": True,
            "is_discounted_line": True,
            "trending_count": 90000,
        },
        {"player": "C", "team": "CCC", "league": "WNBA", "stat": "Points", "line": 17.5, "trending_count": 80000},
    ]

    suggestions = suggest_entries(raw_props, "WNBA", Platform.PRIZEPICKS, limit=3, leg_count=2)

    adjusted_sides = {
        (prop.player.name, prop.direction)
        for suggestion in suggestions
        for prop in suggestion.entry.props
        if prop.adjusted_line
    }
    assert ("A", "Under") not in adjusted_sides
    assert all(direction == "Over" for player, direction in adjusted_sides if player == "A")
    assert ("B", "Over") in adjusted_sides


def test_partial_game_market_cannot_be_normalized_into_full_game_suggestion():
    raw_props = [
        {"player": "Kelsey Mitchell", "team": "IND", "league": "WNBA", "stat": "1Q Points", "line": 6.5},
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 18.5},
        {"player": "B", "team": "BBB", "league": "WNBA", "stat": "Rebounds", "line": 7.5},
    ]

    suggestions = suggest_entries(raw_props, "WNBA", Platform.UNDERDOG, limit=2, leg_count=2)

    assert suggestions
    assert all(prop.player.name != "Kelsey Mitchell" for row in suggestions for prop in row.entry.props)


def test_generators_reuse_forecasts_across_leg_counts(monkeypatch):
    import analytics.entry_suggestions as module

    calls = {"count": 0}
    original = module.forecast_prop

    def tracked(*args, **kwargs):
        calls["count"] += 1
        return original(*args, history=[
            {"actual": 20 + index % 3, "status": "played", "game_date": f"2026-07-{index + 1:02d}", "game": f"A@B-{index}"}
            for index in range(20)
        ], **{key: value for key, value in kwargs.items() if key != "history"})

    monkeypatch.setattr(module, "forecast_prop", tracked)
    module._FORECAST_CACHE.clear()
    props = [
        {"player": name, "team": name, "league": "WNBA", "stat": "Points", "line": 20.5, "game": "A @ B"}
        for name in ("A", "B", "C")
    ]

    suggest_entries(props, "WNBA", Platform.UNDERDOG, limit=1, leg_count=2)
    suggest_entries(props, "WNBA", Platform.UNDERDOG, limit=1, leg_count=3)

    assert calls["count"] == 3


def test_daily_card_generation_reuses_converted_candidates(monkeypatch):
    import analytics.entry_suggestions as module

    calls = {"count": 0}
    original = module._props_from_feed

    def tracked(*args, **kwargs):
        calls["count"] += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(module, "_props_from_feed", tracked)
    props = [
        {"player": name, "team": name, "league": "WNBA", "stat": "Points", "line": 20.5, "game": "A @ B"}
        for name in ("A", "B", "C")
    ]
    cache = {}

    suggest_entries(props, "WNBA", Platform.PRIZEPICKS, limit=1, leg_count=2, candidate_cache=cache)
    suggest_entries(props, "WNBA", Platform.PRIZEPICKS, limit=1, leg_count=3, candidate_cache=cache)

    assert calls["count"] == 3


def test_feedback_is_calculated_once_per_candidate_not_per_combination(monkeypatch):
    calls = {"history": 0, "adjustments": 0}
    history = [{"status": "Settled", "result": "Win"} for _ in range(5)]

    def feedback_history():
        calls["history"] += 1
        return history

    def adjustment(confidence, prop, entries):
        calls["adjustments"] += 1
        assert entries is history
        return 0.0

    monkeypatch.setattr(suggestions_module, "settled_feedback_entries", feedback_history)
    monkeypatch.setattr(suggestions_module, "feedback_adjustment", adjustment)
    raw_props = [
        {"player": f"Player {index}", "team": f"T{index}", "league": "WNBA", "stat": "Points", "line": 10.5 + index}
        for index in range(12)
    ]

    suggestions = suggest_entries(raw_props, "WNBA", Platform.PRIZEPICKS, limit=2, leg_count=5, apply_feedback=True)

    assert suggestions
    assert calls["history"] == 1
    assert calls["adjustments"] <= 48
def test_prizepicks_demon_lines_are_modeled_as_over_only() -> None:
    raw_props = [
        {"player": "Premium Player", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 40.5, "standard_line": 20.5, "odds_type": "demon", "adjusted_odds": True},
        {"player": "Standard One", "team": "BBB", "league": "WNBA", "stat": "Points", "line": 18.5, "odds_type": "standard"},
        {"player": "Standard Two", "team": "CCC", "league": "WNBA", "stat": "Rebounds", "line": 7.5, "odds_type": "standard"},
    ]

    candidates = suggestions_module._props_from_feed(raw_props[0], Platform.PRIZEPICKS)

    assert len(candidates) == 1
    assert candidates[0].player.name == "Premium Player"
    assert candidates[0].direction == "Over"


def test_standard_line_with_adjusted_odds_keeps_standard_offer_identity() -> None:
    raw = {
        "player": "Standard Player", "team": "AAA", "league": "NBA", "stat": "Points",
        "line": 25.5, "standard_line": 25.5, "odds_type": "standard",
        "adjusted_odds": True, "projection_id": "offer-1", "game": "AAA @ BBB",
        "game_time": "2026-11-03T00:30:00+00:00",
    }

    props = suggestions_module._props_from_feed(raw, Platform.PRIZEPICKS)

    assert props
    assert all(not prop.adjusted_line for prop in props)
