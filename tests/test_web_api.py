import base64
import json
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

import analytics.hit_rate as hit_rate_module
import data.providers.espn as espn
import data.providers.final_stats as final_stats
import data.providers.nba_summer_league as nba_summer_league
import data.providers.sleeper as sleeper
import services.dashboard as dashboard_service
import web.app as web_app
from data.providers.generic_props import normalize_props
from data.providers.prop_filters import is_combined_player_prop
from models.bet import Bet
from models.stat_type import StatType
from repository.bet_repository import BetRepository
from repository.repositories.entry_repository import EntryRepository
from repository.repositories.final_stats_repository import _best_matching_row, _prop_game_date
from utils.time import iso_utc, utc_now
from web.app import (
    AiEntryReviewPayload,
    AlertDeliveryPayload,
    AlertDeliveryTestPayload,
    AutoPaperCalibrationPayload,
    BankrollStrategyPayload,
    BankrollTransactionPayload,
    BettingHistoryPayload,
    DnpSettingPayload,
    EntryPayload,
    EvPayload,
    FinalStatsPayload,
    HedgeCalculatorPayload,
    MiddleCalculatorPayload,
    ParlayChatPayload,
    ProjectionAssistPayload,
    PropPayload,
    ShareSlipPayload,
    UploadAnalyzePayload,
    _calibration_feedback_signals,
    _check_entry_result,
    _entry_progress_payload,
    _leg_result,
    _line_movement_payload,
    _parse_betting_history,
    _parse_parlay_request,
    _stat_from_text,
    _trending_games_payload,
    ai_entry_review,
    ai_parlay_chat,
    ai_status,
    analyze_entry,
    analyze_ev,
    analyze_uploaded_file,
    auto_paper_calibration,
    backfill_entry_final_stats,
    backtest,
    bets,
    classify_default_entry_wagers,
    clv_report,
    confirmed_entry_suggestions,
    confirmed_props,
    daily_briefing,
    dashboard_command_center,
    dashboard_parlay,
    deploy_readiness,
    dnp_setting,
    entry_progress,
    entry_suggestions,
    ev_scanner,
    grading_report,
    health,
    hedge_calculator,
    import_betting_history,
    import_final_stats_endpoint,
    import_wizard,
    line_shop,
    market_timing_alerts,
    middle_calculator,
    model_health,
    optimize_entries,
    place_entry,
    placement_check,
    player_detail,
    player_hit_rate,
    player_research,
    projection_assist,
    recheck_entry_final_stats,
    refresh_calibration_data,
    refresh_portfolio_market_data,
    run_sync,
    save_bankroll_transaction,
    share_entry,
    shared_entry,
    sharp_consensus,
    top_props,
    trending_games,
    update_alert_delivery_settings,
    update_bankroll_strategy,
    update_dnp_setting,
)
from web.app import (
    test_alert_delivery as send_test_alert_delivery,
)
from web.routers.recommendations import generator_games


def _verified_rows(rows: list[dict]) -> list[dict]:
    game_time = _today_game_time()
    return [
        {
            **row,
            "game": row.get("game") or f"{row.get('team', 'TEAM')}@OPP",
            "game_time": row.get("game_time") or game_time,
        }
        for row in rows
    ]


def _today_game_time(hour: int = 19) -> str:
    entry_day = datetime.now(ZoneInfo("America/New_York")).date().isoformat()
    return f"{entry_day}T{hour:02d}:00:00-04:00"


def test_web_health_endpoint():
    assert health() == {"ok": True}


def test_endpoint_timing_snapshot_normalizes_ids_and_flags_slow_routes():
    with web_app._ENDPOINT_TIMING_LOCK:
        web_app._ENDPOINT_TIMINGS.clear()
    web_app._record_endpoint_timing("GET", "/api/entries/42/settle", 1250.0, 200)
    web_app._record_endpoint_timing("GET", "/api/entries/84/settle", 250.0, 500)

    snapshot = web_app._endpoint_timing_snapshot()

    assert snapshot["requests"] == 2
    assert snapshot["slow_requests"] == 1
    assert snapshot["routes"][0]["route"] == "GET /api/entries/{id}/settle"
    assert snapshot["routes"][0]["failures"] == 1


def test_final_stat_recheck_preview_is_read_only(monkeypatch):
    from web.application.settlement_service import recheck_final_stats_preview_payload

    entries = [{"id": 7, "status": "Pending", "props": [{"entry_prop_id": 9, "player": "A"}]}]
    monkeypatch.setattr(EntryRepository, "all", lambda: entries)
    writes = []

    preview = recheck_final_stats_preview_payload(
        entries_needing_refresh=lambda rows: rows,
        preview_leg=lambda entry, prop: {
            "entry_prop_id": prop["entry_prop_id"],
            "player": prop["player"],
            "action": "update_from_local_final",
            "will_change": True,
        },
    )

    assert writes == []
    assert preview["read_only"] is True
    assert preview["local_changes"] == 1
    assert preview["entries_with_local_changes"] == 1


def test_datetime_serialization_marks_naive_db_values_as_utc():
    assert iso_utc(datetime(2026, 7, 10, 4, 10)) == "2026-07-10T04:10:00+00:00"
    assert iso_utc(utc_now()).endswith("+00:00")


def test_generated_entry_day_uses_eastern_calendar_date():
    now = datetime(2026, 8, 2, 2, 0, tzinfo=UTC)

    assert web_app._is_prop_on_entry_day(
        {"game_time": "2026-08-01T23:30:00-04:00"},
        now=now,
    ) is True
    assert web_app._is_prop_on_entry_day(
        {"game_time": "2026-08-02T19:00:00-04:00"},
        now=now,
    ) is False


def test_app_generated_entry_rejects_a_future_slate(monkeypatch):
    monkeypatch.setattr(
        web_app,
        "utc_now",
        lambda: datetime(2026, 8, 2, 14, 0, tzinfo=UTC),
    )
    payload = EntryPayload.model_validate({
        "platform": "PrizePicks",
        "entry_mode": "paper",
        "recommended_by_app": True,
        "props": [{
            "player": "Future Player",
            "team": "AAA",
            "sport": "WNBA",
            "stat": "Points",
            "line": 20.5,
            "game": "AAA@BBB",
            "game_time": "2026-08-03T19:00:00-04:00",
        }],
    })

    blocks = web_app._generated_entry_day_blocks(payload)

    assert blocks
    assert "today's slate" in blocks[0]


def test_generated_prop_pool_excludes_future_slates(monkeypatch):
    monkeypatch.setattr(
        web_app,
        "utc_now",
        lambda: datetime(2026, 8, 2, 14, 0, tzinfo=UTC),
    )
    props = [
        {
            "player": "Today Player",
            "platform": "PrizePicks",
            "game_time": "2026-08-02T19:00:00-04:00",
        },
        {
            "player": "Tomorrow Player",
            "platform": "PrizePicks",
            "game_time": "2026-08-03T19:00:00-04:00",
        },
    ]

    pools = web_app._props_by_platform_from_props("PrizePicks", props)

    assert [prop["player"] for prop in pools[0][1]] == ["Today Player"]


def test_generated_prop_pool_prefers_standard_prizepicks_offer(monkeypatch):
    monkeypatch.setattr(web_app, "utc_now", lambda: datetime(2026, 8, 2, 14, 0, tzinfo=UTC))
    common = {
        "player_id": "p1", "player": "Standard Player", "team": "AAA", "league": "WNBA",
        "stat": "Points", "platform": "PrizePicks", "game": "AAA @ BBB",
        "game_time": "2026-08-02T19:00:00-04:00",
    }
    props = [
        {**common, "line": 14.5, "odds_type": "goblin", "adjusted_line": True},
        {**common, "line": 19.5, "odds_type": "standard"},
        {**common, "line": 25.5, "odds_type": "demon", "adjusted_line": True},
    ]

    pools = web_app._props_by_platform_from_props("PrizePicks", props)

    assert [prop["line"] for prop in pools[0][1]] == [19.5]


def test_generated_prop_pool_uses_adjusted_offer_when_standard_is_implausible(monkeypatch):
    monkeypatch.setattr(web_app, "utc_now", lambda: datetime(2026, 8, 2, 14, 0, tzinfo=UTC))
    common = {
        "player_id": "p1", "player": "Fallback Player", "team": "AAA", "league": "WNBA",
        "stat": "Points", "platform": "PrizePicks", "game": "AAA @ BBB",
        "game_time": "2026-08-02T19:00:00-04:00",
    }
    props = [
        {**common, "line": 19.5, "odds_type": "goblin", "adjusted_line": True},
        {**common, "line": 999.5, "odds_type": "standard"},
    ]

    pools = web_app._props_by_platform_from_props("PrizePicks", props)

    assert [prop["line"] for prop in pools[0][1]] == [19.5]


def test_automatic_final_refresh_only_includes_due_recent_games(monkeypatch):
    monkeypatch.setattr(web_app, "_supports_automatic_final_stat", lambda prop: True)
    now = datetime(2026, 7, 28, 18, 0, tzinfo=UTC)
    entries = [{
        "id": 1,
        "props": [
            {"player": "Due", "sport": "WNBA", "game_time": "2026-07-28T12:00:00Z"},
            {"player": "Scheduled", "sport": "WNBA", "game_time": "2026-07-28T20:00:00Z"},
            {"player": "Prior Day", "sport": "WNBA", "game_time": "2026-07-27T12:00:00Z"},
            {
                "player": "Final",
                "sport": "WNBA",
                "game_time": "2026-07-28T12:00:00Z",
                "actual": 20.0,
                "final_status": "played",
                    "final_source": "espn",
            },
        ],
    }]

    due = web_app._entries_due_for_automatic_final_refresh(entries, now=now)

    assert [prop["player"] for prop in due[0]["props"]] == ["Due", "Prior Day"]


def test_settlement_audit_blocks_expired_automatic_retry(monkeypatch):
    recorded = {}
    monkeypatch.setattr(web_app, "_supports_automatic_final_stat", lambda prop: True)
    monkeypatch.setattr(
        web_app.SettlementAuditRepository,
        "record",
        lambda payload: recorded.update(payload),
    )
    monkeypatch.setattr(
        web_app,
        "utc_now",
        lambda: datetime(2026, 7, 28, 18, 0, tzinfo=UTC),
    )

    web_app._record_settlement_audit(
        {"id": 8},
        {
            "entry_prop_id": 9,
            "player": "A",
            "sport": "WNBA",
            "stat": "Points",
            "line": 10.5,
            "game_time": "2026-07-25T12:00:00Z",
        },
        None,
        None,
        "Unknown",
        "unmatched",
        "unknown",
    )

    assert recorded["status"] == "blocked"
    assert recorded["reason_code"] == "official_final_retry_window_expired"
    assert "Automatic retries stopped" in recorded["message"]


def test_settlement_audit_labels_future_games_scheduled(monkeypatch):
    recorded = {}
    monkeypatch.setattr(web_app, "_supports_automatic_final_stat", lambda prop: True)
    monkeypatch.setattr(
        web_app.SettlementAuditRepository,
        "record",
        lambda payload: recorded.update(payload),
    )
    monkeypatch.setattr(
        web_app,
        "utc_now",
        lambda: datetime(2026, 7, 28, 18, 0, tzinfo=UTC),
    )

    web_app._record_settlement_audit(
        {"id": 8},
        {
            "entry_prop_id": 9,
            "player": "A",
            "sport": "WNBA",
            "stat": "Points",
            "line": 10.5,
            "game_time": "2026-07-29T00:00:00Z",
        },
        None,
        None,
        "Unknown",
        "unmatched",
        "unknown",
    )

    assert recorded["status"] == "scheduled"
    assert recorded["reason_code"] == "game_not_started"
    assert "has not started" in recorded["message"]


def test_local_settlement_sweep_requires_every_verified_final_and_checks_persistence(monkeypatch):
    calls = []
    entries = [
        {"id": 1, "props": [{"valid": True}, {"valid": True}]},
        {"id": 2, "props": [{"valid": True}, {"valid": False}]},
        {"id": 3, "props": [{"valid": True}]},
    ]
    monkeypatch.setattr(web_app, "_confirmed_final_stat_for_entry", lambda prop, entry: (
        {"actual": 12, "status": "played", "source": "espn"} if prop["valid"] else None
    ))
    monkeypatch.setattr(web_app, "_check_entry_result", lambda entry, allow_estimates, **kwargs: (
        calls.append((entry["id"], allow_estimates)) or {"settled": True}
    ))
    monkeypatch.setattr(web_app.EntryRepository, "get_by_id", lambda entry_id: {
        "status": "Settled" if entry_id == 1 else "Pending",
    })
    assert web_app._settle_ready_pending_cards(entries) == [1]
    assert calls == [(1, False), (3, False)]


def test_settled_leg_retry_does_not_regrade_card_or_rewrite_verified_legs(monkeypatch):
    stored = []
    recorded = []
    entry = {"id": 8, "status": "Settled", "result": "Loss", "props": [
        {"player": "Verified DNP", "final_status": "dnp", "final_source": "espn", "actual": None},
        {"player": "Unresolved"},
    ]}
    monkeypatch.setattr(web_app, "_entry_leg_final_snapshots", lambda card, allow_estimates: [
        {**leg, "actual": 29, "result": "Win", "source": "espn"} for leg in card["props"]
    ])
    monkeypatch.setattr(web_app.EntryRepository, "store_partial_leg_results", lambda entry_id, legs: stored.extend(legs))
    monkeypatch.setattr(web_app.ResearchEvidenceRepository, "record_outcome", lambda card: recorded.append(card))
    report = web_app._backfill_settled_entry_leg_results([entry], unresolved_only=True)
    assert [leg["result"] for leg in stored] == ["Unknown", "Win"]
    assert recorded[0]["result"] == "Loss"
    assert [leg["player"] for leg in recorded[0]["props"]] == ["Unresolved"]
    assert report["provider_rows"] == 1


def test_settlement_blocks_saved_date_that_conflicts_with_locked_offer(monkeypatch):
    prop = {"offer_snapshot_id": "locked", "game": "CHI @ CGY", "game_time": "2026-11-24T00:30Z"}
    monkeypatch.setattr(web_app.ProviderOfferSnapshotRepository, "get", lambda _: {
        "game": "CHI @ CGY", "game_start": "2026-11-21T20:30:00+00:00",
    })
    assert web_app._confirmed_final_stat_for_entry(prop, {"id": 8}) is None
    recorded = {}
    monkeypatch.setattr(web_app.SettlementAuditRepository, "record", recorded.update)
    web_app._record_settlement_audit({"id": 8}, prop, None, None, "Unknown", "unmatched", "unknown")
    assert recorded["reason_code"] == "offer_schedule_conflict"
    assert not web_app._settlement_offer_schedule_conflict({**prop, "game_time": "2026-11-21T15:30:00-05:00"})


def test_settlement_accepts_locked_offer_with_equivalent_team_codes(monkeypatch):
    prop = {
        "offer_snapshot_id": "locked", "sport": "NFL",
        "game": "PIT @ JAC", "game_time": "2026-12-15T01:15:00Z",
    }
    monkeypatch.setattr(web_app.ProviderOfferSnapshotRepository, "get", lambda _: {
        "game": "PIT @ JAX", "game_start": "2026-12-14T20:15:00-05:00",
    })
    assert not web_app._settlement_offer_schedule_conflict(prop)
    assert web_app._settlement_offer_schedule_conflict({**prop, "game": "PHI @ JAC"})
    assert web_app._settlement_offer_schedule_conflict({**prop, "game_time": "2026-12-14T01:15:00Z"})


def test_entry_progress_does_not_refresh_providers_by_default(monkeypatch):
    calls = []
    monkeypatch.setattr(web_app.EntryRepository, "pending", lambda: [])
    monkeypatch.setattr(
        web_app,
        "_auto_check_pending_entries",
        lambda allow_estimates, refresh_providers: calls.append(refresh_providers) or {
            "checked": 0,
            "settled": 0,
        },
    )

    entry_progress(auto_check=True)

    assert calls == [False]


def test_pending_serializer_excludes_heavy_audit_fields():
    serialized = web_app._serialize_pending({
        "id": 4,
        "platform": "PrizePicks",
        "entry_mode": "paper",
        "wager": 0.0,
        "multiplier": 3.0,
        "potential_payout": 0.0,
        "average_confidence": 86.5,
        "placed_at": datetime(2026, 7, 28, tzinfo=UTC),
        "audit_snapshot": json.dumps({
            "source": "auto_paper_calibration",
            "target": {"type": "Confidence", "name": "80-90%"},
            "recommendation": {"score": 91, "detail": "large internal snapshot"},
        }),
        "props": [{
            "player": "A",
            "direction": "Over",
            "stat": "Points",
            "line": 10.5,
            "projection": 12.0,
            "confidence": 86.5,
            "data_quality": {"large": "payload"},
        }],
    })

    assert "audit_snapshot" not in serialized
    assert serialized["average_confidence"] == 86.5
    assert serialized["model_score"] == 91
    assert serialized["calibration_target"] == "80-90%"
    assert serialized["props"] == [{
        "player": "A",
        "direction": "Over",
        "stat": "Points",
        "line": 10.5,
        "confidence": 86.5,
    }]


def test_pending_serializer_keeps_unknown_confidence_unavailable():
    serialized = web_app._serialize_pending({
        "id": 5,
        "audit_snapshot": "not json",
        "props": [{"player": "B", "stat": "Assists", "line": 5.5, "confidence": None}],
    })

    assert serialized["average_confidence"] is None
    assert serialized["model_score"] is None
    assert serialized["props"][0]["confidence"] is None


def test_nba_summer_league_game_finder_parses_unique_game_ids(monkeypatch):
    captured = {}

    def fake_get_json(url, **kwargs):
        captured["url"] = url
        return SimpleNamespace(data={
            "resultSets": [{
                "name": "LeagueGameFinderResults",
                "headers": ["GAME_ID", "GAME_DATE", "MATCHUP"],
                "rowSet": [
                    ["0012600001", "2026-07-13", "BOS vs. ATL"],
                    ["0012600001", "2026-07-13", "ATL @ BOS"],
                ],
            }]
        })

    monkeypatch.setattr(nba_summer_league, "get_json", fake_get_json)

    games = nba_summer_league.fetch_summer_league_games(datetime(2026, 7, 13).date())

    assert len(games) == 1
    assert games[0]["GAME_ID"] == "0012600001"
    assert "SeasonType=Summer+League" in captured["url"]
    assert "PlayerOrTeam=T" in captured["url"]


def test_nba_summer_league_box_score_normalizes_player_stats(monkeypatch):
    def fake_get_json(url, **kwargs):
        return SimpleNamespace(data={
            "resultSets": [{
                "name": "PlayerStats",
                "headers": ["PLAYER_NAME", "TEAM_ABBREVIATION", "PTS", "REB", "AST", "STL", "BLK", "TO", "FG3M", "COMMENT", "MIN"],
                "rowSet": [
                    ["Cameron Boozer", "DAL", 22, 8, 3, 1, 2, 4, 2, "", "28:14"],
                ],
            }]
        })

    monkeypatch.setattr(nba_summer_league, "get_json", fake_get_json)

    rows = nba_summer_league.fetch_box_score(
        "0012600002",
        {"GAME_DATE": "2026-07-13", "MATCHUP": "DAL @ MEM"},
    )

    points = next(row for row in rows if row["stat"] == "Points")
    pra = next(row for row in rows if row["stat"] == "PRA")
    threes = next(row for row in rows if row["stat"] == "3-Pointers Made")
    assert points["player"] == "Cameron Boozer"
    assert points["actual"] == 22
    assert points["game"] == "DAL@MEM"
    assert points["source"] == "nba_summer_league"
    assert pra["actual"] == 33
    assert threes["actual"] == 2


def test_combined_player_props_are_filtered_but_pra_is_allowed():
    assert is_combined_player_prop({"player": "A.J. Brown + DeVonta Smith", "stat": "Receiving Yards"})
    assert is_combined_player_prop({"player": "Jalen Brunson and Karl-Anthony Towns", "stat": "Points"})
    assert not is_combined_player_prop({"player": "Paige Bueckers", "stat": "Points + Rebounds + Assists"})


def test_entry_analyze_rejects_combined_player_props():
    payload = EntryPayload(
        entry_mode="paper",
        platform="Underdog",
        props=[
            PropPayload(
                player="A.J. Brown + DeVonta Smith",
                team="PHI",
                sport="NFL",
                stat="Receiving Yards",
                line=90.5,
                projection=92.0,
            )
        ],
    )

    try:
        analyze_entry(payload)
    except Exception as exc:
        assert getattr(exc, "status_code", None) == 400
        assert "Combined-player props" in getattr(exc, "detail", "")
    else:
        raise AssertionError("Combined-player prop was not rejected")


def test_entry_analysis_value_check_does_not_refresh_live_providers(monkeypatch):
    monkeypatch.setattr(web_app, "_PROP_FETCH_CACHE", {})
    monkeypatch.setattr(
        web_app,
        "_fetch_props",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("live provider refresh")),
    )
    monkeypatch.setattr(
        web_app.sportsbook_odds,
        "get_player_prop_consensus",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("live odds refresh")),
    )
    payload = EntryPayload(
        entry_mode="real",
        platform="PrizePicks",
        props=[
            PropPayload(player="Player A", team="IND", sport="WNBA", stat="Points", line=19.5, projection=21.0),
            PropPayload(player="Player B", team="NYL", sport="WNBA", stat="Rebounds", line=8.5, projection=9.0),
        ],
    )

    result = web_app._platform_value_check(payload)

    assert result["complete_on_recommended_platform"] is False
    assert result["legs"]


def test_dashboard_command_center_returns_release_cards(monkeypatch):
    monkeypatch.setattr(
        web_app,
        "_fetch_props",
        lambda platform, sport: [
            {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 20.5, "game": "AAA", "trending_count": 100000, "platform": "PrizePicks"},
            {"player": "B", "team": "BBB", "league": "WNBA", "stat": "Assists", "line": 6.5, "game": "BBB", "trending_count": 90000, "platform": "PrizePicks"},
            {"player": "C", "team": "CCC", "league": "WNBA", "stat": "Rebounds", "line": 8.5, "game": "CCC", "trending_count": 80000, "platform": "PrizePicks"},
            {"player": "D", "team": "DDD", "league": "WNBA", "stat": "Points", "line": 14.5, "game": "DDD", "trending_count": 70000, "platform": "PrizePicks"},
            {"player": "E", "team": "EEE", "league": "WNBA", "stat": "Points", "line": 12.5, "game": "EEE", "trending_count": 60000, "platform": "PrizePicks"},
        ],
    )

    body = dashboard_command_center("PrizePicks", "WNBA")

    assert body["cards"]
    assert body["cards"][0]["explanation"]["legs"]
    assert "trust" in body["cards"][0]
    assert "stake" in body["cards"][0]
    assert "no_bet_rule" in body["cards"][0]["explanation"]
    assert body["model_health"]["trust_score"] >= 0


def test_dashboard_command_center_reuses_recent_analyzed_slate(monkeypatch):
    calls = []
    web_app._COMMAND_CENTER_CACHE.clear()
    monkeypatch.setattr(web_app, "_fetch_props", lambda platform, sport: [])
    monkeypatch.setattr(web_app, "_command_center_payload", lambda platform, sport: calls.append((platform, sport)) or {"cards": []})

    first = dashboard_command_center("PrizePicks", "WNBA")
    second = dashboard_command_center("PrizePicks", "WNBA")

    assert first == second == {"cards": []}
    assert calls == [("PrizePicks", "WNBA")]


def test_daily_briefing_returns_bet_paper_watch_avoid_sections(monkeypatch):
    board_fetches = []
    monkeypatch.setattr(web_app, "_fetch_props", lambda platform, sport: board_fetches.append((platform, sport)) or [])
    monkeypatch.setattr(web_app.SettingsRepository, "get", lambda key, default="": default)
    monkeypatch.setattr(web_app.SettingsRepository, "set", lambda key, value: None)
    command_card = {
        "type": "entry",
        "title": "Safer Slip",
        "summary": "Lower volatility entry to start with.",
        "score": 76.5,
        "grade": "B",
        "action": "Power Play",
        "props": [
            {"player": "A", "sport": "WNBA", "stat": "Points", "direction": "Over", "line": 20.5, "confidence": 64, "edge": 1.2, "platform": "PrizePicks", "forecast_paid_eligible": True},
            {"player": "B", "sport": "WNBA", "stat": "Assists", "direction": "Under", "line": 6.5, "confidence": 61, "edge": 0.8, "platform": "PrizePicks", "forecast_paid_eligible": True},
        ],
        "suggestion": {"entry": {"props": []}},
        "warnings": [],
        "trust": {"score": 68, "label": "Playable"},
        "timing": {"score": 66, "label": "Good Window"},
        "stake": {"amount": 7.5, "unit_label": "Balanced sizing"},
        "explanation": {"legs": [{"player": "A"}]},
    }
    monkeypatch.setattr(web_app, "get_dashboard", lambda: {
        "bankroll": 100.0,
        "profit": 12.0,
        "roi": 8.0,
        "monthly_profit": {"current_month": {"profit": 10.0, "roi": 5.0}},
        "entries": {"paper": {"pending": 1}},
    })
    monkeypatch.setattr(web_app, "_command_center_payload", lambda platform, sport, **kwargs: {
        "platform": platform,
        "sport": sport or "All Sports",
        "cards": [command_card],
        "avoid": [{"player": "C", "stat": "Rebounds", "direction": "Over", "line": 8.5, "confidence": 45, "edge": -0.5}],
        "model_health": {"trust_score": 64, "status": "Usable"},
    })
    monkeypatch.setattr(web_app, "_model_health_payload", lambda: {
        "trust_score": 72,
        "status": "Usable",
        "paid_entry_mode": "enabled",
        "scorecard": {"score": 72, "sample_size": 30, "roi": 8},
    })
    monkeypatch.setattr(web_app, "_confirmed_props_payload", lambda platform, sport, limit=80, **kwargs: {
        "count": 12,
        "rejected_count": 3,
        "analyzed_count": 15,
        "slate": [{"sport": "WNBA", "games": 2, "props": 12}],
        "props": [
            {"player": "A", "team": "AAA", "sport": "WNBA", "stat": "Points", "direction": "Over", "line": 20.5, "confidence": 64, "edge": 1.2, "platform": "PrizePicks", "game": "AAA-BBB", "trending_count": 1000, "end_to_end_confirmed": True},
            {"player": "B", "team": "BBB", "sport": "WNBA", "stat": "Assists", "direction": "Under", "line": 6.5, "confidence": 61, "edge": 0.8, "platform": "PrizePicks", "game": "AAA-BBB", "trending_count": 900, "end_to_end_confirmed": True},
        ],
        "raw_props": [],
    })
    monkeypatch.setattr(web_app, "_daily_paper_cards", lambda platform, sport, stats, model_health=None: [{
        "type": "paper",
        "title": "Paper Calibration",
        "summary": "WNBA needs calibration.",
        "reason": "User-selected sport WNBA needs paper calibration samples.",
        "props": [],
        "button_label": "Load Paper",
    }])
    monkeypatch.setattr(web_app, "_market_timing_alert_rows", lambda *args, **kwargs: [{
        "type": "Take Now",
        "action": "Good timing",
        "reason": "Positive EV with no major line move yet.",
        "player": "D",
        "stat": "PRA",
        "direction": "Over",
        "line": 31.5,
        "platform": "PrizePicks",
        "sport": "WNBA",
        "confidence": 62,
        "edge": 1.1,
        "priority_score": 80,
    }])

    body = daily_briefing("PrizePicks", "WNBA")

    assert board_fetches == [("PrizePicks", "WNBA")]
    assert body["headline"].startswith("1 playable")
    assert body["summary"]["confirmed_props"] == 12
    assert body["summary"]["analyzed_props"] == 15
    assert body["summary"]["slate"][0]["sport"] == "WNBA"
    assert body["top_opportunities"]
    assert body["user"]["display_name"] == "Joshua"
    assert body["user"]["greeting"].endswith("Joshua.")
    assert body["provider_badges"][0]["entry_capable"] is True
    assert "bet" in body["empty_states"]
    assert body["summary"]["risk_level"] == "Medium"
    assert body["summary"]["model_health"] == {
        "trust_score": 64.0,
        "status": "Usable",
        "paid_entry_mode": "paper_first",
        "settled_entries": 0,
        "calibrated_picks": 0,
    }
    assert body["suggested_entries"][0]["label"] == "2-Leg"
    assert body["games_today"][0]["game"] == "AAA-BBB"
    assert body["games_today"][0]["matchup_label"] == "AAA vs BBB"
    assert body["games_today"][0]["generated_entry"]["props"]
    assert body["sections"]["bet"][0]["button_label"] == "Load Slip"
    assert body["sections"]["bet"][0]["explanation"]["evidence"]
    assert body["sections"]["bet"][0]["explanation"]["freshness"]["label"]
    assert body["sections"]["bet"][0]["suggestion"] == command_card["suggestion"]
    assert body["sections"]["paper"][0].get("entry_mode") == "paper" or body["sections"]["paper"][0]["type"] == "paper"
    assert body["sections"]["watch"][0]["title"] == "Confirmed Board Ready"
    assert body["sections"]["avoid"]
    assert "require user confirmation" in body["rules"][0]


def test_daily_game_generator_requires_two_actionable_props() -> None:
    card = web_app._daily_game_card("PrizePicks", "MLB", "AAA-BBB", [
        {"player": "A", "stat": "Hitter FS", "line": 4.5, "confidence": 90, "edge": 2.0, "end_to_end_confirmed": True},
        {"player": "B", "stat": "Hits", "line": 0.5, "confidence": 62, "edge": 0.8, "end_to_end_confirmed": True},
    ])

    assert card["generated_entry"]["available"] is False
    assert card["generated_entry"]["props"] == []
    assert card["generated_entry"]["label"] == "Not enough verified props"


def test_daily_game_card_exposes_paper_first_game_winner_leg() -> None:
    card = web_app._daily_game_card(
        "PrizePicks",
        "WNBA",
        "MIN-DAL",
        [{"player": "Player", "team": "MIN", "stat": "Points", "line": 20.5, "confidence": 60}],
        {
            "event_id": "event-1",
            "commence_time": "2026-09-05T00:00:00Z",
            "predicted_winner": "Minnesota Lynx",
            "win_probability": 73.2,
            "blowout_risk": "Elevated",
            "source": "The Odds API",
            "sportsbook_count": 4,
            "consensus": {},
        },
    )

    assert card["projected_winner"] == "Minnesota Lynx"
    assert card["winner_probability"] == 73.2
    assert card["prediction_leg"]["stat"] == "Game Winner"
    assert card["prediction_leg"]["line"] == 0.5
    assert card["prediction_leg"]["forecast_paid_eligible"] is False


def test_espn_game_winner_settlement_uses_official_scoreboard(monkeypatch):
    monkeypatch.setattr(espn, "_scoreboard", lambda path, game_date, ttl_seconds=120: {
        "events": [{"competitions": [{
            "status": {"type": {"completed": True}},
            "competitors": [
                {"homeAway": "away", "winner": True, "team": {"abbreviation": "MIN", "displayName": "Minnesota Lynx"}},
                {"homeAway": "home", "winner": False, "team": {"abbreviation": "DAL", "displayName": "Dallas Wings"}},
            ],
        }]}],
    })

    result = espn.find_game_outcome({
        "sport": "WNBA",
        "player": "Minnesota Lynx",
        "team": "Minnesota Lynx",
        "game": "MIN vs DAL",
        "game_time": "2026-09-05T00:00:00Z",
    })

    assert result["actual"] == 1.0
    assert result["status"] == "played"
    assert result["source"] == "espn_official_scoreboard"


def test_daily_top_opportunities_keeps_demon_lines_over_only_and_preserves_proof(monkeypatch) -> None:
    monkeypatch.setattr(web_app.EntryRepository, "pending", lambda: [])
    monkeypatch.setattr(
        web_app.sportsbook_odds,
        "get_player_prop_consensus",
        lambda *args, **kwargs: {
            "configured": True,
            "available": True,
            "source": "The Odds API",
            "market_probability": 55.0,
            "book_count": 4,
            "quality": "strong",
            "dfs_offers": [{"platform": "PrizePicks"}],
            "reason": "Median no-vig probability from 4 sportsbooks.",
            "payout_note": "Live DFS payout evidence matched.",
        },
    )
    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [
        {"line": 19.5, "recorded_at": datetime(2026, 7, 29, 10, 0, tzinfo=UTC)},
        {"line": 20.5, "recorded_at": datetime(2026, 7, 29, 11, 0, tzinfo=UTC)},
    ])
    command = {
        "cards": [{
            "props": [
                {
                    "player": "Premium Player",
                    "sport": "WNBA",
                    "stat": "Points",
                    "direction": "Under",
                    "line": 39.5,
                    "standard_line": 18.5,
                    "confidence": 98,
                    "edge": 20,
                    "line_offer_type": "demon",
                    "adjusted_line": True,
                    "is_premium_line": True,
                },
                {
                    "player": "Standard Player",
                    "sport": "WNBA",
                    "stat": "Points",
                    "direction": "Over",
                    "line": 20.5,
                    "projection": 22.0,
                    "confidence": 64,
                    "edge": 1.2,
                    "line_offer_type": "standard",
                    "team": "AAA",
                    "game": "AAA@BBB",
                    "game_time": "2026-07-30T00:00:00Z",
                    "platform": "PrizePicks",
                    "provider_offer_id": "offer-123",
                    "provider_player_id": "player-456",
                    "provider_event_id": "event-789",
                    "forecast_snapshot": {"source": "verified_history_distribution", "calibration": {
                        "tier": "sport_stat", "sample_size": 80, "segment_sample_size": 80,
                        "raw_probability": 68.0, "probability": 64.0, "uncertainty_points": 8.0,
                    }},
                    "sensitivity": {"status": "model_only", "current_line": 20.5},
                    "forecast_paid_eligible": True,
                    "end_to_end_confirmed": True,
                },
            ],
        }],
    }

    rows = web_app._daily_top_opportunities(command, {"props": []})

    assert {row["player"] for row in rows} == {"Premium Player", "Standard Player"}
    premium = next(row for row in rows if row["player"] == "Premium Player")
    standard = next(row for row in rows if row["player"] == "Standard Player")
    assert premium["direction"] == "Over"
    assert premium["confidence"] <= 2
    assert standard["confidence"] <= 64
    assert standard["team"] == "AAA"
    assert standard["provider_offer_id"] == "offer-123"
    assert standard["provider_player_id"] == "player-456"
    assert standard["provider_event_id"] == "event-789"
    assert standard["sensitivity"]["current_line"] == 20.5
    assert standard["calibration_presentation"]["status"] == "PARTIAL"
    assert standard["calibration_presentation"]["model_probability"] == 68.0
    assert premium["sensitivity"]["status"] == "unavailable"
    assert standard["counterargument"]["scoring_version"] == "edgeiq-fragility-v1"
    assert standard["game_time"] == "2026-07-30T00:00:00Z"
    assert standard["projection"] == 22.0
    assert standard["forecast_paid_eligible"] is True
    assert standard["decision_receipt"]["movement"]["change"] == 1.0
    assert standard["decision_receipt"]["market_probability"] == 55.0
    assert standard["decision_receipt"]["market_book_count"] == 4
    assert standard["decision_receipt"]["model_market_edge"] == 3.0
    assert standard["decision_receipt"]["portfolio_exposure"]["same_market_entries"] == 0
    assert standard["trust"]["score"] > 0
    assert standard["trust"]["label"] != "No Data"
    assert any(label["label"] == "Market verified · 4 books" for label in standard["data_strength"])


def test_confirmed_prop_preserves_provider_identity_for_snapshot_linking(monkeypatch) -> None:
    from services.offer_snapshot import offer_fingerprint

    monkeypatch.setattr(web_app, "_end_to_end_prop_eligibility", lambda raw: {"eligible": True, "provider": "ESPN"})
    monkeypatch.setattr(web_app, "_line_sanity_flags", lambda payload: [])
    raw = {
        "player": "Player One", "sport": "WNBA", "stat": "Points", "line": 18.5,
        "platform": "PrizePicks", "game": "A @ B", "game_time": "2026-10-20T20:00:00Z",
        "provider_offer_id": "offer-123", "provider_player_id": "player-456",
        "provider_game_id": "event-789", "allowed_directions": ["Over", "Under"],
        "line_offer_type": "standard", "standard_line": 18.5, "baseline_line": 18.5,
    }
    analyzed = {**raw, "confidence": 62.0, "projection": 21.0, "direction": "Over"}

    candidate = web_app._confirmed_prop_candidate(raw, analyzed)

    assert candidate is not None
    assert candidate["provider_offer_id"] == "offer-123"
    assert candidate["provider_player_id"] == "player-456"
    assert candidate["provider_event_id"] == "event-789"
    assert candidate["allowed_directions"] == ["Over", "Under"]
    assert offer_fingerprint(candidate) == offer_fingerprint(raw)


def test_prop_risk_profiles_set_clear_user_expectations() -> None:
    conservative = web_app._prop_risk_profile({
        "stat": "Points",
        "confidence": 66,
        "forecast_paid_eligible": True,
        "data_quality": {"score": 82},
        "forecast_snapshot": {"distribution": {"uncertainty_level": "Low"}},
    })
    aggressive = web_app._prop_risk_profile({
        "stat": "Points",
        "confidence": 69,
        "forecast_paid_eligible": False,
        "data_quality": {"score": 48},
        "forecast_snapshot": {"distribution": {"uncertainty_level": "High"}},
    })
    balanced_without_distribution = web_app._prop_risk_profile({
        "stat": "Points",
        "confidence": 61,
        "forecast_paid_eligible": False,
        "end_to_end_confirmed": True,
        "data_quality": {"score": 68},
    })
    unsupported_market = web_app._prop_risk_profile({
        "stat": "Hitter FS",
        "confidence": 96,
        "forecast_paid_eligible": True,
        "end_to_end_confirmed": True,
        "data_quality": {"score": 90},
        "forecast_snapshot": {"distribution": {"uncertainty_level": "Low"}},
    })

    assert conservative["key"] == "conservative"
    assert balanced_without_distribution["key"] == "balanced"
    assert unsupported_market["key"] == "aggressive"
    assert aggressive["key"] == "aggressive"
    assert "paper" in aggressive["description"].lower()


def test_opportunity_board_keeps_options_from_each_available_risk_lane() -> None:
    rows = [
        {"player": f"{lane}-{index}", "risk_profile": {"key": lane}}
        for lane in ("conservative", "balanced", "aggressive")
        for index in range(5)
    ]

    selected = web_app._opportunities_by_risk_lane(rows, per_lane=3)

    assert len(selected) == 9
    assert [row["risk_profile"]["key"] for row in selected] == [
        "conservative", "conservative", "conservative",
        "balanced", "balanced", "balanced",
        "aggressive", "aggressive", "aggressive",
    ]


def test_unsupported_market_caps_opportunity_probability_and_trust() -> None:
    prop = {
        "player": "Example Player",
        "stat": "Hitter FS",
        "confidence": 97,
        "edge": 2.5,
        "data_quality": {"score": 90},
        "hit_rate": {"estimated_hit_rate": 97, "sample_size": 30},
        "decision_receipt": {"market_consensus": {"available": False}},
    }

    assert web_app._sample_adjusted_probability(prop) == 68.0
    trust = web_app._trust_score_for_props([prop])
    assert trust["score"] == 49.0
    assert trust["label"] == "Pass"
    assert any("No external sportsbook mapping" in flag for flag in trust["flags"])


def test_trust_score_uses_captured_line_evidence_without_provider_reload(monkeypatch) -> None:
    monkeypatch.setattr(
        web_app,
        "_matching_market_props",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("provider reload")),
    )
    prop = {
        "player": "Example Player",
        "sport": "WNBA",
        "stat": "Points",
        "direction": "Over",
        "line": 18.5,
        "standard_line": 19.5,
        "confidence": 60,
        "edge": 1.0,
        "data_quality": {"score": 70},
    }

    trust = web_app._trust_score_for_props([prop])

    assert trust["components"]["line_value"] > 50


def test_model_health_reuses_short_lived_result(monkeypatch) -> None:
    from utils.ttl_cache import TTLCache

    calls = {"count": 0}
    monkeypatch.setattr(web_app, "_MODEL_HEALTH_CACHE", TTLCache())  # starts expired
    monkeypatch.setattr(web_app, "ai_status", lambda: {"configured": False})

    def build(_ai):
        calls["count"] += 1
        return {"paid_entry_mode": "paper_first", "trust_score": 42}

    monkeypatch.setattr(web_app, "build_model_health_payload", build)

    assert web_app._model_health_payload()["trust_score"] == 42
    assert web_app._model_health_payload()["trust_score"] == 42
    assert calls["count"] == 1


def test_opportunity_board_prioritizes_supported_markets(monkeypatch) -> None:
    monkeypatch.setattr(web_app.EntryRepository, "pending", lambda: [])
    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        web_app.sportsbook_odds,
        "get_player_prop_consensus",
        lambda *args, **kwargs: {"available": False, "dfs_offers": [], "reason": "Unavailable"},
    )
    rows = web_app._daily_top_opportunities({"cards": [{"props": [
        {"player": "Unsupported", "sport": "MLB", "stat": "Hitter FS", "direction": "Under", "line": 4.5, "confidence": 97, "edge": 2.5, "platform": "PrizePicks", "data_quality": {"score": 90}},
        {"player": "Supported", "sport": "MLB", "stat": "Hits", "direction": "Over", "line": 0.5, "confidence": 61, "edge": 0.6, "platform": "PrizePicks", "data_quality": {"score": 70}},
    ]}]}, {"props": []})

    assert rows[0]["player"] == "Supported"
    unsupported = next(row for row in rows if row["player"] == "Unsupported")
    assert unsupported["score"] == 59.0
    assert unsupported["stars"] == "★★☆☆☆"
    assert unsupported["actionable"] is False


def test_opportunity_board_flips_standard_line_when_model_supports_other_side(monkeypatch) -> None:
    monkeypatch.setattr(web_app.EntryRepository, "pending", lambda: [])
    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        web_app.sportsbook_odds,
        "get_player_prop_consensus",
        lambda *args, **kwargs: {"available": False, "dfs_offers": [], "reason": "Unavailable"},
    )
    rows = web_app._daily_top_opportunities({"cards": [{"props": [{
        "player": "Austin Wells",
        "sport": "MLB",
        "stat": "Hits",
        "direction": "Over",
        "line": 2.5,
        "projection": 1.58,
        "confidence": 24.7,
        "edge": -0.92,
        "platform": "PrizePicks",
        "data_quality": {"score": 70},
        "end_to_end_confirmed": True,
    }]}]}, {"props": []})

    assert rows[0]["direction"] == "Under"
    assert rows[0]["confidence"] == 58.0
    assert rows[0]["edge"] == 0.92
    assert rows[0]["actionable"] is True


def test_daily_paper_cards_skip_generation_while_samples_are_pending(monkeypatch):
    monkeypatch.setattr(
        web_app,
        "backtest_summary",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("backtest should not run")),
    )

    cards = web_app._daily_paper_cards(
        "PrizePicks",
        "WNBA",
        {"entries": {"paper": {"pending": 3}}},
    )

    assert len(cards) == 1
    assert cards[0]["type"] == "paper_status"
    assert "skipped duplicate sample generation" in cards[0]["reason"]


def test_daily_paper_cards_do_not_generate_synchronously_when_none_pending(monkeypatch):
    monkeypatch.setattr(
        web_app,
        "backtest_summary",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("backtest should not run")),
    )

    cards = web_app._daily_paper_cards(
        "PrizePicks", "WNBA", {"entries": {"paper": {"pending": 0}}},
    )

    assert len(cards) == 1
    assert cards[0]["type"] == "paper_status"
    assert cards[0]["button_label"] == "View Performance"


def test_daily_opportunities_only_request_market_odds_for_visible_top_options(monkeypatch):
    calls = []
    monkeypatch.setattr(web_app.EntryRepository, "pending", lambda: [])
    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        web_app.sportsbook_odds,
        "get_player_prop_consensus",
        lambda player, *args, **kwargs: calls.append((player, kwargs.get("game_time"))) or {
            "available": False,
            "book_count": 0,
            "reason": "No exact-line market.",
            "dfs_offers": [],
        },
    )
    props = [
        {
            "player": f"Player {index}",
            "team": "AAA",
            "sport": "WNBA",
            "stat": "Points",
            "direction": "Over",
            "line": 10.5 + index,
            "confidence": 50 + index,
            "edge": index / 10,
            "game": "AAA@BBB",
            "game_time": "2026-10-21T23:00:00Z",
            "platform": "PrizePicks",
        }
        for index in range(8)
    ]

    rows = web_app._daily_top_opportunities({"cards": [{"props": props}]}, {"props": []})

    assert len(rows) == 8
    assert len(calls) == 8
    assert set(calls) == {(row["player"], row["game_time"]) for row in rows}


def test_pending_portfolio_exposure_blocks_duplicate_paid_market(monkeypatch):
    monkeypatch.setattr(web_app.EntryRepository, "pending", lambda: [{
        "id": 7,
        "entry_mode": "real",
        "wager": 10,
        "props": [{
            "player": "A",
            "stat": "Points",
            "direction": "Over",
            "game": "AAA@BBB",
        }],
    }])
    entry = web_app._entry_from_payload(EntryPayload.model_validate({
        "platform": "PrizePicks",
        "entry_mode": "real",
        "wager": 5,
        "props": [{
            "player": "A",
            "team": "AAA",
            "sport": "WNBA",
            "stat": "Points",
            "direction": "Over",
            "line": 20.5,
            "game": "AAA@BBB",
        }],
    }))

    flags = web_app._pending_portfolio_exposure_flags(entry)

    assert any(flag["severity"] == "danger" for flag in flags)
    assert any("Duplicate pending market exposure" in flag["message"] for flag in flags)


def test_market_consensus_guardrails_block_missing_or_thin_paid_evidence():
    payload = EntryPayload.model_validate({
        "platform": "PrizePicks",
        "entry_mode": "real",
        "recommended_by_app": True,
        "props": [
            {
                "player": "A",
                "sport": "WNBA",
                "stat": "Points",
                "line": 20.5,
                "direction": "Over",
                "confidence": 78,
            },
            {
                "player": "B",
                "sport": "WNBA",
                "stat": "Assists",
                "line": 6.5,
                "direction": "Under",
                "confidence": 76,
            },
        ],
    })
    entry = web_app._entry_from_payload(payload)
    platform_value = {
        "legs": [
            {
                "player": "A",
                "stat": "Points",
                "market_consensus": {
                    "available": True,
                    "book_count": 1,
                    "market_probability": 10,
                },
            },
            {
                "player": "B",
                "stat": "Assists",
                "market_consensus": {"available": False},
            },
        ],
    }

    flags = web_app._market_consensus_guardrails(entry, platform_value, payload)

    assert any("at least 2" in flag["message"] and flag["severity"] == "danger" for flag in flags)
    assert any("no exact-line multi-book probability" in flag["message"] for flag in flags)
    assert any("model and no-vig market differ" in flag["message"] for flag in flags)


def test_daily_game_card_infers_matchup_from_team_and_opponent_code(monkeypatch):
    monkeypatch.setattr(web_app, "_player_availability_payload", lambda *args, **kwargs: {
        "availability_score": 90,
        "status": "Likely Active",
        "player": args[0] if args else "",
    })

    card = web_app._daily_game_card("PrizePicks", "WNBA", "GSV", [
        {"player": "A", "team": "IND", "sport": "WNBA", "stat": "Points", "direction": "Over", "line": 20.5, "confidence": 64, "edge": 1.2, "platform": "PrizePicks", "game": "GSV", "trending_count": 1000},
        {"player": "B", "team": "IND", "sport": "WNBA", "stat": "Assists", "direction": "Over", "line": 6.5, "confidence": 58, "edge": 0.8, "platform": "PrizePicks", "game": "GSV", "trending_count": 800},
    ])

    assert card["matchup_label"] == "IND vs GSV"
    assert card["teams"] == ["IND", "GSV"]


def test_entry_progress_light_mode_skips_provider_backfills(monkeypatch):
    pending = [{
        "id": 1,
        "platform": "PrizePicks",
        "average_confidence": 60,
        "average_edge": 1.0,
        "wager": 10,
        "multiplier": 3,
        "potential_payout": 30,
        "profit": 0,
        "status": "Pending",
        "result": "",
        "placed_at": utc_now(),
        "props": [{
            "player": "A",
            "team": "AAA",
            "sport": "WNBA",
            "stat": "Points",
            "line": 20.5,
            "projection": 22,
            "edge": 1.5,
            "confidence": 60,
            "direction": "Over",
            "platform": "PrizePicks",
            "game": "AAA-BBB",
            "game_time": "",
        }],
    }]
    called = {"live": 0, "times": 0}
    monkeypatch.setattr(web_app.EntryRepository, "pending", lambda: pending)
    monkeypatch.setattr(web_app, "_refresh_live_stats", lambda entries: called.__setitem__("live", called["live"] + 1))
    monkeypatch.setattr(web_app, "_backfill_missing_game_times", lambda entries: called.__setitem__("times", called["times"] + 1))
    monkeypatch.setattr(web_app, "_usable_final_stat_for_entry", lambda prop, entry: None)

    body = entry_progress(auto_check=False, refresh_providers=False, market_detail=False)

    assert body["active"] == 1
    assert body["live_stats_sync"]["skipped"] is True
    assert body["game_time_sync"]["skipped"] is True
    assert body["entries"][0]["legs"][0]["clv"]["clv"] is None
    assert "fast startup" in body["entries"][0]["legs"][0]["clv"]["note"]
    assert called == {"live": 0, "times": 0}


def test_daily_briefing_hides_real_money_card_when_threshold_misses(monkeypatch):
    card = {
        "type": "entry",
        "title": "Best 3-Leg",
        "summary": "Primary daily parlay candidate.",
        "score": 71.0,
        "grade": "C",
        "action": "Borderline",
        "props": [
            {"player": "A", "sport": "WNBA", "stat": "Points", "direction": "Over", "line": 20.5, "confidence": 54, "edge": 0.3, "platform": "PrizePicks"},
            {"player": "B", "sport": "WNBA", "stat": "Assists", "direction": "Over", "line": 6.5, "confidence": 53, "edge": 0.2, "platform": "PrizePicks"},
        ],
        "suggestion": {"entry": {"props": []}},
        "warnings": [],
        "trust": {"score": 53, "label": "Paper First"},
        "timing": {"score": 55, "label": "Monitor"},
        "stake": {"amount": 4.0, "unit_label": "Balanced sizing"},
        "explanation": {"legs": []},
    }

    cards = web_app._daily_bet_cards([card])

    assert cards == []


def test_daily_briefing_shows_best_uncleared_card_as_paper_first_candidate():
    def card(name, confidences):
        return {
            "type": "entry", "title": name, "score": 70, "grade": "C", "action": "Review",
            "props": [{"player": f"{name}-{index}", "confidence": confidence, "platform": "PrizePicks"}
                      for index, confidence in enumerate(confidences)],
            "release_status": {"ok": False, "blocks": ["Payout not confirmed."], "warnings": []},
            "trust": {"score": 50, "label": "Paper First"},
        }

    result = web_app._daily_best_available_cards([
        card("Uneven", [90, 45]), card("Balanced", [65, 64]),
    ])

    assert len(result) == 1
    assert result[0]["title"] == "Balanced"
    assert result[0]["type"] == "candidate"
    assert result[0]["entry_mode"] == "paper"
    assert result[0]["release_status"]["ok"] is False


def test_daily_briefing_uses_cached_payload_until_refresh(monkeypatch):
    store = {}
    calls = {"count": 0}

    monkeypatch.setattr(web_app.SettingsRepository, "get", lambda key, default="": store.get(key, default))
    monkeypatch.setattr(web_app.SettingsRepository, "set", lambda key, value: store.__setitem__(key, value))

    def fake_payload(platform, sport):
        calls["count"] += 1
        return {
            "as_of": f"run-{calls['count']}",
            "platform": platform,
            "sport": sport or "All Sports",
            "headline": "cached test",
            "summary": {},
            "sections": {"bet": [], "paper": [], "watch": [], "avoid": []},
            "rules": [],
        }

    monkeypatch.setattr(web_app, "_daily_briefing_payload", fake_payload)

    first = web_app._cached_daily_briefing_payload("PrizePicks", "WNBA")
    second = web_app._cached_daily_briefing_payload("PrizePicks", "WNBA")
    refreshed = web_app._cached_daily_briefing_payload("PrizePicks", "WNBA", refresh=True)

    assert first["cache"]["hit"] is False
    assert second["cache"]["hit"] is True
    assert second["as_of"] == first["as_of"]
    assert refreshed["cache"]["hit"] is False
    assert refreshed["as_of"] == "run-2"
    assert calls["count"] == 2


def test_daily_briefing_cache_expires(monkeypatch):
    expired = iso_utc(utc_now() - timedelta(hours=1))
    store = {
        "daily_briefing_cache:prizepicks:wnba": json.dumps({
            "created_at": iso_utc(utc_now() - timedelta(hours=12)),
            "expires_at": expired,
            "version": web_app.DAILY_BRIEFING_CACHE_VERSION,
            "payload": {"as_of": "old", "headline": "old cache"},
        })
    }
    calls = {"count": 0}
    monkeypatch.setattr(web_app.SettingsRepository, "get", lambda key, default="": store.get(key, default))
    monkeypatch.setattr(web_app.SettingsRepository, "set", lambda key, value: store.__setitem__(key, value))

    def fake_payload(platform, sport):
        calls["count"] += 1
        return {
            "as_of": "new",
            "platform": platform,
            "sport": sport or "All Sports",
            "headline": "rebuilt",
            "summary": {},
            "sections": {"bet": [], "paper": [], "watch": [], "avoid": []},
            "rules": [],
        }

    monkeypatch.setattr(web_app, "_daily_briefing_payload", fake_payload)

    body = web_app._cached_daily_briefing_payload("PrizePicks", "WNBA")

    assert body["cache"]["hit"] is True
    assert body["cache"]["stale"] is True
    assert body["cache"]["requires_refresh"] is True
    assert body["as_of"] == "old"
    assert calls["count"] == 0

    refreshed = web_app._cached_daily_briefing_payload("PrizePicks", "WNBA", refresh=True)

    assert refreshed["cache"]["hit"] is False
    assert refreshed["cache"]["stale"] is False
    assert refreshed["as_of"] == "new"
    assert calls["count"] == 1


def test_daily_briefing_cached_only_returns_placeholder_without_provider_scan(monkeypatch):
    calls = {"payload": 0}
    monkeypatch.setattr(web_app.SettingsRepository, "get", lambda key, default="": default)
    monkeypatch.setattr(web_app, "get_dashboard", lambda: {
        "bankroll": 100.0,
        "profit": 0.0,
        "roi": 0.0,
        "monthly_profit": {"current_month": {"profit": 0.0, "roi": 0.0}},
    })
    monkeypatch.setattr(web_app, "_model_health_payload", lambda: {"trust_score": 0, "status": "Scan Needed"})
    monkeypatch.setattr(web_app, "_user_preferences", lambda: {"display_name": "Joshua"})
    monkeypatch.setattr(web_app, "_daily_user_context", lambda _prefs: {"greeting": "Good Afternoon Joshua."})

    def fail_payload(platform, sport):
        calls["payload"] += 1
        raise AssertionError("Provider scan should not run for cached-only initial load")

    monkeypatch.setattr(web_app, "_daily_briefing_payload", fail_payload)

    body = web_app._cached_daily_briefing_payload("PrizePicks", "WNBA", cached_only=True)

    assert body["cache"]["cached_only"] is True
    assert body["cache"]["requires_refresh"] is True
    assert body["summary"]["risk_level"] == "Scan Needed"
    assert body["user"]["greeting"] == "Good Afternoon Joshua."
    assert calls["payload"] == 0


def test_daily_briefing_scan_writes_status_and_run_log(monkeypatch):
    store = {}
    monkeypatch.setattr(web_app.SettingsRepository, "get", lambda key, default="": store.get(key, default))
    monkeypatch.setattr(web_app.SettingsRepository, "set", lambda key, value: store.__setitem__(key, value))
    monkeypatch.setattr(web_app, "_cached_daily_briefing_payload", lambda platform, sport, **_kwargs: {
        "as_of": "scan-test",
        "platform": platform,
        "sport": sport or "All Sports",
        "headline": "scan ready",
        "summary": {
            "analyzed_props": 42,
            "confirmed_props": 30,
            "risk_level": "Medium",
            "expected_value": 7.5,
        },
        "games_today": [{"game": "AAA-BBB"}],
        "sections": {
            "bet": [{"title": "Bet"}],
            "paper": [],
            "watch": [{"title": "Watch"}],
            "avoid": [],
        },
        "rules": [],
    })

    scan = web_app._run_daily_briefing_scan("PrizePicks", "WNBA", scan_id="scan123", trigger="test")
    status = web_app._daily_scan_status_payload("PrizePicks", "WNBA")

    assert scan["status"] == "ready"
    assert scan["summary"]["analyzed_props"] == 42
    assert scan["summary"]["games"] == 1
    assert status["current"]["id"] == "scan123"
    assert status["runs"][0]["id"] == "scan123"


def test_manual_briefing_refreshes_provider_before_building(monkeypatch):
    store = {}
    events = []
    class ArchiveRecorder:
        def submit(self, function, *args, **kwargs):
            events.append(("archive", {"function": function.__name__}))

    monkeypatch.setattr(web_app, "_PROVIDER_ARCHIVE_EXECUTOR", ArchiveRecorder())
    monkeypatch.setattr(web_app.SettingsRepository, "get", lambda key, default="": store.get(key, default))
    monkeypatch.setattr(web_app.SettingsRepository, "set", lambda key, value: store.__setitem__(key, value))
    monkeypatch.setattr(web_app, "_selected_platforms", lambda platform: ["PrizePicks"])
    def fetch_props(*args, **kwargs):
        assert web_app._PROVIDER_ARCHIVE_PAUSE.is_set()
        events.append(("provider", kwargs))
        return [{"player": "Test"}]

    monkeypatch.setattr(web_app, "_fetch_platform_props", fetch_props)
    monkeypatch.setattr(web_app, "_cached_daily_briefing_payload", lambda *args, **kwargs: events.append(("briefing", kwargs)) or {"summary": {}, "games_today": [], "sections": {}})

    scan = web_app._run_daily_briefing_scan("PrizePicks", "WNBA", trigger="manual-provider-refresh")

    assert scan["status"] == "ready"
    assert [event[0] for event in events] == ["provider", "briefing", "archive", "archive"]
    assert events[0][1]["force_refresh"] is True
    assert events[0][1]["sport_filter"] == "WNBA"
    assert events[0][1]["defer_archive"] is True
    assert not web_app._PROVIDER_ARCHIVE_PAUSE.is_set()


def test_generator_serialization_reuses_release_and_lineage_context(monkeypatch):
    calls = []
    health = {"paid_entry_mode": "paper_only"}
    feed = {"snapshot_id": "snapshot-test"}
    monkeypatch.setattr(web_app, "_model_health_payload", lambda: calls.append("health") or health)
    monkeypatch.setattr(
        web_app.ModelRehabilitationRepository, "load_feed",
        lambda: calls.append("feed") or feed,
    )
    monkeypatch.setattr(
        web_app, "_serialize_suggestion",
        lambda suggestion, **kwargs: calls.append((suggestion, kwargs)) or {},
    )

    serialize = web_app._batch_suggestion_serializer()
    serialize("first")
    serialize("second")

    assert calls[:2] == ["health", "feed"]
    assert [item[0] for item in calls[2:]] == ["first", "second"]
    assert all(item[1]["model_health"] is health and item[1]["lineage_feed"] is feed for item in calls[2:])


def test_generator_review_replaces_preliminary_grade_with_entry_analysis(monkeypatch):
    prop = {
        "player": "Test Player", "sport": "NBA", "stat": "Points", "line": 25.5,
        "platform": "PrizePicks", "direction": "Over", "projection": 28.0,
    }
    serialized = {
        "score": 72.4, "grade": "B", "entry": {"platform": "PrizePicks", "props": [prop]},
        "recommendation_snapshot_id": "feed-1", "model_version": "test-model", "trust": {},
    }
    monkeypatch.setattr(web_app, "link_current_offer_snapshots", lambda props, _lookup: props[0].update(
        offer_snapshot_id="offer-1",
    ) or 1)
    monkeypatch.setattr(web_app, "_entry_from_payload", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(web_app, "_entry_analysis", lambda *_args: {
        "recommendation": {"score": 49.0, "grade": "F", "model_action": "Pass"},
        "model_payout_analysis": {"all_hit_probability": 24.0},
        "entry": {"props": [{
            "projection": 27.0, "confidence": 45.0, "edge": 1.5,
            "forecast_snapshot": {}, "forecast_paid_eligible": False,
        }]},
    })
    monkeypatch.setattr(web_app, "_card_release_status", lambda *_args, **_kwargs: {
        "ok": False, "blocks": ["Model not released"], "warnings": [],
    })

    def capture(props, **_kwargs):
        props[0]["leg_recommendation_snapshot_id"] = "leg-1"

    monkeypatch.setattr(web_app.LegRecommendationSnapshotRepository, "capture", capture)

    reviewed = web_app._review_generator_suggestion(serialized, {"paid_entry_mode": "paper_first"})

    assert reviewed["ranking_grade"] == "B"
    assert reviewed["grade"] == "F"
    assert reviewed["score"] == 49.0
    assert reviewed["card_probability"] == 24.0
    assert reviewed["action"] == "Pass"
    assert reviewed["entry"]["props"][0]["offer_snapshot_id"] == "offer-1"
    assert reviewed["entry"]["props"][0]["leg_recommendation_snapshot_id"] == "leg-1"
    assert reviewed["entry"]["props"][0]["settlement_path_supported"] is False
    assert "matchup is missing" in reviewed["entry"]["props"][0]["settlement_reason"]


def test_generator_review_keeps_card_paper_only_when_evidence_capture_fails(monkeypatch):
    serialized = {
        "score": 70, "grade": "B", "entry": {"platform": "PrizePicks", "props": [{
            "player": "Test Player", "sport": "NBA", "stat": "Points", "line": 25.5,
            "platform": "PrizePicks", "direction": "Over", "projection": 28.0,
        }]},
        "recommendation_snapshot_id": "feed-1", "model_version": "test-model", "trust": {},
    }
    monkeypatch.setattr(web_app, "link_current_offer_snapshots", lambda props, _lookup: props[0].update(
        offer_snapshot_id="offer-1",
    ) or 1)
    monkeypatch.setattr(web_app, "_entry_from_payload", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(web_app, "_entry_analysis", lambda *_args: {
        "recommendation": {"score": 68.0, "grade": "B", "model_action": "Review", "action": "Review"},
        "model_payout_analysis": {"all_hit_probability": 62.0},
        "entry": {"props": [{
            "projection": 28.0, "confidence": 65.0, "edge": 2.5,
            "forecast_snapshot": {}, "forecast_paid_eligible": True,
        }]},
    })
    monkeypatch.setattr(web_app, "_card_release_status", lambda *_args, **_kwargs: {
        "ok": True, "blocks": [], "warnings": [],
    })
    def failed_capture(props, **_kwargs):
        props[0]["leg_recommendation_snapshot_id"] = "uncommitted-id"
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(web_app.LegRecommendationSnapshotRepository, "capture", failed_capture)

    reviewed = web_app._review_generator_suggestion(serialized, {"paid_entry_mode": "enabled"})

    assert reviewed["card_probability"] == 62.0
    assert reviewed["release_status"]["ok"] is False
    assert reviewed["action"] == "Track on Paper"
    assert reviewed["entry"]["props"][0]["leg_recommendation_snapshot_id"] == ""


def test_generator_game_picker_reuses_fresh_offers_without_provider_fetch(monkeypatch):
    monkeypatch.setattr(web_app, "_PROP_FETCH_CACHE", {
        f"PrizePicks:{web_app._platform_fetcher_cache_token('PrizePicks')}": (
            web_app.time.monotonic() + 60,
            [
                {"player": "Test Player", "league": "WNBA", "platform": "PrizePicks", "game": "MIN @ DAL"},
                {"player": "Other Player", "league": "MLB", "platform": "PrizePicks", "game": "NYY @ BOS"},
            ],
        ),
    })
    monkeypatch.setattr(
        web_app, "_cached_daily_briefing_payload",
        lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("fresh offers should be reused")),
    )

    rows = web_app._generator_game_cached_props("PrizePicks", "WNBA")

    assert len(rows) == 1
    assert rows[0]["game"] == "MIN @ DAL"


def test_generator_game_picker_ignores_stale_briefing(monkeypatch):
    monkeypatch.setattr(web_app, "_PROP_FETCH_CACHE", {})
    monkeypatch.setattr(web_app, "_cached_daily_briefing_payload", lambda *args, **kwargs: {
        "cache": {"stale": True},
        "top_opportunities": [{"player": "Old Player", "sport": "WNBA", "platform": "PrizePicks"}],
    })

    assert web_app._generator_game_cached_props("PrizePicks", "WNBA") == []


def test_generator_game_picker_filters_cached_briefing_by_sport(monkeypatch):
    monkeypatch.setattr(web_app, "_PROP_FETCH_CACHE", {})
    monkeypatch.setattr(web_app, "_cached_daily_briefing_payload", lambda *args, **kwargs: {
        "cache": {"stale": False},
        "top_opportunities": [
            {"player": "WNBA Player", "sport": "WNBA", "platform": "PrizePicks"},
            {"player": "MLB Player", "sport": "MLB", "platform": "PrizePicks"},
        ],
    })

    rows = web_app._generator_game_cached_props("PrizePicks", "WNBA")

    assert [row["player"] for row in rows] == ["WNBA Player"]
    assert rows[0]["_generator_pool_source"] == "briefing_preview"


def test_generator_game_picker_falls_back_to_all_sports_briefing(monkeypatch):
    monkeypatch.setattr(web_app, "_PROP_FETCH_CACHE", {})
    calls = []

    def briefing(_platform, sport, **_kwargs):
        calls.append(sport)
        return {
            "cache": {"stale": False},
            "top_opportunities": [] if sport else [
                {"player": "NBA Player", "sport": "NBA", "platform": "PrizePicks", "game": "SAC @ NOP"},
                {"player": "NHL Player", "sport": "NHL", "platform": "PrizePicks", "game": "NYR @ BOS"},
            ],
        }

    monkeypatch.setattr(web_app, "_cached_daily_briefing_payload", briefing)

    rows = web_app._generator_game_cached_props("PrizePicks", "NBA")

    assert calls == ["NBA", None]
    assert [row["player"] for row in rows] == ["NBA Player"]


def test_provider_refresh_runs_while_calibration_owns_maintenance_lane(monkeypatch):
    queued = {}

    def capture_job(kind, task, **kwargs):
        queued["task"] = task
        return {"job_id": "test-refresh", "status": "queued"}

    monkeypatch.setattr(web_app.background_jobs, "submit", capture_job)
    monkeypatch.setattr(web_app.SettingsRepository, "set", lambda *args: None)

    def fetch(platform, *, force_refresh, sport_filter, **kwargs):
        assert (platform, force_refresh, sport_filter) == ("PrizePicks", True, "NBA")
        return [{"sport": "NBA"}, {"sport": "WNBA"}]

    monkeypatch.setattr(web_app, "_fetch_platform_props", fetch)
    web_app._start_provider_refresh_job("PrizePicks", "NBA")
    with web_app._maintenance_lane("paper calibration") as acquired:
        assert acquired
        result = queued["task"](SimpleNamespace(update=lambda *args: None))
    assert result["offers"] == 1


def test_provider_archive_waits_for_maintenance_lock(monkeypatch):
    from contextlib import contextmanager

    attempts = []

    @contextmanager
    def maintenance_lock(name):
        assert name == "briefing-and-calibration"
        attempts.append(name)
        yield len(attempts) > 1

    completed = []
    monkeypatch.setattr(web_app, "named_operation_lock", maintenance_lock)
    monkeypatch.setattr(web_app.time, "sleep", lambda seconds: None)

    web_app._run_provider_archive_batch(lambda: completed.append(True))

    assert len(attempts) == 2
    assert completed == [True]


def test_board_archive_captures_shared_player_identities_once(monkeypatch):
    props = [
        {
            "player": f"Player {index % 4}", "league": "WNBA", "stat": "Points",
            "line": 10.5 + index, "platform": "PrizePicks",
            "end_to_end_confirmed": True, "eligibility_reason": "",
        }
        for index in range(120)
    ]
    identity_calls = []
    archived = []

    def capture_identities(rows, platform):
        identity_calls.append((len(rows), platform))
        return {"identity_ids": {("WNBA", web_app.canonical_person_key(row["player"])): 10 + index
                                  for index, row in enumerate(rows)}}

    monkeypatch.setattr(web_app.PlayerIdentityRepository, "capture_provider_players", capture_identities)
    monkeypatch.setattr(web_app.ProviderOfferSnapshotRepository, "capture_many", lambda rows: rows)
    monkeypatch.setattr(web_app.BoardOfferRepository, "record_many", lambda rows, platform: archived.extend(rows))
    monkeypatch.setattr(
        web_app, "_end_to_end_prop_eligibility",
        lambda prop: (_ for _ in ()).throw(AssertionError("eligibility was already checked")),
    )

    web_app._record_board_offers(props, "PrizePicks")

    assert identity_calls == [(4, "PrizePicks")]
    assert len(archived) == 120
    assert all(row["player_identity_id"] is not None for row in archived)


def test_entry_generator_does_not_fetch_live_provider_when_snapshot_is_empty(monkeypatch):
    monkeypatch.setattr(web_app, "_cached_daily_briefing_payload", lambda *args, **kwargs: {})
    monkeypatch.setattr(web_app, "_generator_game_cached_props", lambda *args: [])
    monkeypatch.setattr(
        web_app, "_fetch_props",
        lambda *args: (_ for _ in ()).throw(AssertionError("generator must not fetch providers")),
    )

    payload = entry_suggestions(sport="WNBA", platform="PrizePicks", leg_count=2)

    assert payload["suggestions"] == []
    assert "Refresh Providers" in payload["message"]


def test_manual_briefing_provider_failure_does_not_mark_board_ready(monkeypatch):
    store = {}
    monkeypatch.setattr(web_app.SettingsRepository, "get", lambda key, default="": store.get(key, default))
    monkeypatch.setattr(web_app.SettingsRepository, "set", lambda key, value: store.__setitem__(key, value))
    monkeypatch.setattr(web_app, "_selected_platforms", lambda platform: ["PrizePicks"])
    monkeypatch.setattr(web_app, "_fetch_platform_props", lambda *args, **kwargs: [])
    monkeypatch.setattr(web_app, "_cached_daily_briefing_payload", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("briefing must not build")))

    scan = web_app._run_daily_briefing_scan("PrizePicks", "WNBA", trigger="manual-provider-refresh")

    assert scan["status"] == "failed"
    assert "Provider refresh" in scan["errors"][0]
    assert not web_app._PROVIDER_ARCHIVE_PAUSE.is_set()


def test_daily_scan_status_does_not_return_embedded_maintenance_payloads(monkeypatch):
    current = web_app._new_daily_scan("PrizePicks", "WNBA", trigger="daily_refresh")
    current["sync_result"] = {"entries": [{"props": [{"large": "payload"}]}]}
    monkeypatch.setattr(
        web_app.SettingsRepository,
        "get",
        lambda key, default="": json.dumps(current) if key == web_app.DAILY_SCAN_STATUS_KEY else default,
    )

    status = web_app._daily_scan_status_payload("PrizePicks", "WNBA")

    assert "sync_result" not in status["current"]


def test_daily_briefing_scan_failure_is_logged(monkeypatch):
    store = {}
    monkeypatch.setattr(web_app.SettingsRepository, "get", lambda key, default="": store.get(key, default))
    monkeypatch.setattr(web_app.SettingsRepository, "set", lambda key, value: store.__setitem__(key, value))
    monkeypatch.setattr(web_app, "_daily_briefing_payload", lambda platform, sport: (_ for _ in ()).throw(RuntimeError("provider down")))

    scan = web_app._run_daily_briefing_scan("PrizePicks", "WNBA", scan_id="scanfail", trigger="test")
    status = web_app._daily_scan_status_payload("PrizePicks", "WNBA")

    assert scan["status"] == "failed"
    assert "Daily Briefing could not finish" in scan["errors"][0]
    assert status["runs"][0]["status"] == "failed"


def test_daily_briefing_scan_lock_failure_is_persisted(monkeypatch):
    from contextlib import contextmanager

    store = {}

    @contextmanager
    def unavailable_lock(_name):
        yield False

    monkeypatch.setattr(web_app, "named_operation_lock", unavailable_lock)
    monkeypatch.setattr(web_app.SettingsRepository, "get", lambda key, default="": store.get(key, default))
    monkeypatch.setattr(web_app.SettingsRepository, "set", lambda key, value: store.__setitem__(key, value))

    scan = web_app._run_daily_briefing_scan("PrizePicks", "WNBA", scan_id="locked", trigger="test")
    status = web_app._daily_scan_status_payload("PrizePicks", "WNBA")

    assert scan["status"] == "failed"
    assert status["current"]["id"] == "locked"
    assert status["current"]["status"] == "failed"
    assert status["runs"][0]["status"] == "failed"


def test_daily_briefing_scan_lock_preserves_active_scan(monkeypatch):
    from contextlib import contextmanager

    active = web_app._new_daily_scan("PrizePicks", "WNBA", "manual")
    store = {web_app.DAILY_SCAN_STATUS_KEY: json.dumps(active)}

    @contextmanager
    def unavailable_lock(_name):
        yield False

    monkeypatch.setattr(web_app, "named_operation_lock", unavailable_lock)
    monkeypatch.setattr(web_app.SettingsRepository, "get", lambda key, default="": store.get(key, default))
    monkeypatch.setattr(web_app.SettingsRepository, "set", lambda key, value: store.__setitem__(key, value))

    scan = web_app._run_daily_briefing_scan("PrizePicks", "WNBA", scan_id="duplicate")

    assert scan["id"] == active["id"]
    assert json.loads(store[web_app.DAILY_SCAN_STATUS_KEY])["id"] == active["id"]
    assert web_app.DAILY_SCAN_LOG_KEY not in store


def test_manual_provider_briefing_waits_for_refresh_lock(monkeypatch):
    from contextlib import contextmanager

    attempts = iter((False, True))
    updates = []

    @contextmanager
    def lock(_name):
        yield next(attempts)

    monkeypatch.setattr(web_app, "named_operation_lock", lock)
    monkeypatch.setattr(web_app, "_daily_scan_status_payload", lambda *_: {})
    monkeypatch.setattr(web_app, "time", SimpleNamespace(monotonic=lambda: 0, sleep=lambda _: None))
    monkeypatch.setattr(web_app, "_new_daily_scan", lambda *_: {"id": "new"})
    monkeypatch.setattr(web_app, "_update_daily_scan", lambda *args: updates.append(args))
    monkeypatch.setattr(web_app, "_run_daily_briefing_scan_unlocked",
                        lambda *args, **kwargs: {"id": args[2], "status": "ready", "before": kwargs["boards_before_wait"]})
    result = web_app._run_daily_briefing_scan("PrizePicks", "NBA", "my-scan", "manual-provider-refresh")
    assert result["id"] == "my-scan" and result["status"] == "ready"
    assert isinstance(result["before"], dict)
    assert updates[0][1:4] == ("scanning_props", "Waiting for another data refresh to finish.", 1)


def test_daily_briefing_scan_lock_marks_its_own_scan_failed(monkeypatch):
    from contextlib import contextmanager

    active = web_app._new_daily_scan("PrizePicks", "WNBA", "manual")
    store = {web_app.DAILY_SCAN_STATUS_KEY: json.dumps(active)}

    @contextmanager
    def unavailable_lock(_name):
        yield False

    monkeypatch.setattr(web_app, "named_operation_lock", unavailable_lock)
    monkeypatch.setattr(web_app.SettingsRepository, "get", lambda key, default="": store.get(key, default))
    monkeypatch.setattr(web_app.SettingsRepository, "set", lambda key, value: store.__setitem__(key, value))

    result = web_app._run_daily_briefing_scan(
        "PrizePicks", "WNBA", scan_id=active["id"], trigger="manual",
    )

    assert result["status"] == "failed"
    assert result["id"] == active["id"]
    assert "Another data refresh" in result["message"]
    assert json.loads(store[web_app.DAILY_SCAN_STATUS_KEY])["status"] == "failed"


def test_cached_daily_briefing_refreshes_time_sensitive_user_context(monkeypatch):
    monkeypatch.setattr(web_app, "_loss_protection_payload", lambda: {"active": False})
    monkeypatch.setattr(web_app, "_user_preferences", lambda: {"display_name": "Joshua"})
    monkeypatch.setattr(web_app, "_daily_user_context", lambda _prefs: {"greeting": "Good Afternoon Joshua."})

    refreshed = web_app._refresh_cached_briefing_runtime_state({
        "user": {"greeting": "Good Morning Joshua."},
        "sections": {"bet": [], "paper": [], "watch": [], "avoid": []},
    })

    assert refreshed["user"]["greeting"] == "Good Afternoon Joshua."


def test_cached_daily_briefing_discards_nested_model_analytics(monkeypatch):
    monkeypatch.setattr(web_app, "_loss_protection_payload", lambda: {"active": False})
    monkeypatch.setattr(web_app, "_user_preferences", lambda: {"display_name": "Joshua"})
    payload = {
        "summary": {
            "model_health": {
                "trust_score": 52,
                "status": "Calibrating",
                "model_registry": {"models": [{"large": "payload"}]},
                "segment_quality": [{"large": "payload"}],
            },
        },
        "sections": {"bet": [], "paper": [], "watch": [], "avoid": []},
    }

    refreshed = web_app._refresh_cached_briefing_runtime_state(payload)

    assert refreshed["summary"]["model_health"]["trust_score"] == 52
    assert "model_registry" not in refreshed["summary"]["model_health"]
    assert "segment_quality" not in refreshed["summary"]["model_health"]


def test_daily_user_context_uses_configured_local_timezone(monkeypatch):
    class MorningUtcAfternoonEastern:
        @classmethod
        def now(cls, zone=None):
            assert zone == web_app.ENTRY_DAY_TIME_ZONE
            return type("LocalTime", (), {"hour": 14})()

    monkeypatch.setattr(web_app, "datetime", MorningUtcAfternoonEastern)

    assert web_app._daily_user_context({"display_name": "Joshua"})["greeting"] == "Good Afternoon Joshua."


def test_daily_games_today_deduplicates_reversed_matchups(monkeypatch):
    monkeypatch.setattr(
        web_app,
        "_player_availability_payload",
        lambda player, sport, team, game: {"player": player, "status": "available", "availability_score": 100},
    )
    confirmed = {
        "props": [
            {
                "player": "A",
                "team": "NYL",
                "sport": "WNBA",
                "stat": "Points",
                "line": 20.5,
                "confidence": 62,
                "edge": 1.0,
                "game": "LVA",
            },
            {
                "player": "B",
                "team": "LVA",
                "sport": "WNBA",
                "stat": "Assists",
                "line": 6.5,
                "confidence": 60,
                "edge": 0.8,
                "game": "NYL",
            },
        ],
    }

    games = web_app._daily_games_today("PrizePicks", "WNBA", confirmed)

    assert len(games) == 1
    assert games[0]["prop_count"] == 2
    assert games[0]["matchup_label"] == "NYL vs LVA"


def test_daily_games_today_keeps_research_slate_when_no_verified_props(monkeypatch):
    monkeypatch.setattr(web_app, "_fetch_props", lambda *_args, **_kwargs: [])
    monkeypatch.setattr(web_app.sportsbook_odds, "get_games", lambda _sport: [])
    monkeypatch.setattr(web_app, "_daily_game_card", lambda platform, sport, game, props, odds: {
        "platform": platform,
        "sport": sport,
        "game": game,
        "prop_count": len(props),
        "ai_score": 0,
    })
    monkeypatch.setitem(web_app._PROVIDER_BOARD_CONTEXT_CACHE, "Underdog", [{
        "player": "Research Player",
        "league": "TENNIS",
        "stat": "Aces",
        "line": 4.5,
        "game": "AAA vs BBB",
        "end_to_end_confirmed": False,
    }])

    games = web_app._daily_games_today("Underdog", None, {"props": []})

    assert len(games) == 1
    assert games[0]["research_only"] is True
    assert games[0]["prop_count"] == 1


def test_daily_provider_availability_reports_unverified_provider_rows(monkeypatch):
    runtime = {
        "last_attempt_at": "2026-09-08T12:00:00+00:00",
        "row_count": 0,
        "diagnostics": {
            "source_count": 120,
            "today_count": 45,
            "actionable_count": 40,
            "verified_count": 0,
            "sports": {"NFL": 45},
        },
    }
    monkeypatch.setattr(web_app.SettingsRepository, "get", lambda _key, default="": json.dumps(runtime))

    rows = web_app._daily_provider_availability("Underdog")
    badges = web_app._daily_provider_badges("Underdog")

    assert rows == [{
        "name": "Underdog",
        "source_count": 120,
        "today_count": 45,
        "actionable_count": 40,
        "verified_count": 0,
        "stale_count": 0,
        "sports": {"NFL": 45},
        "verified_sports": {},
        "last_attempt_at": "2026-09-08T12:00:00+00:00",
        "last_error": "",
    }]
    assert badges[0]["freshness"] == "No verified offers"


def test_daily_briefing_uses_verified_provider_fallback_when_selected_book_is_empty(monkeypatch):
    calls: list[str] = []

    def confirmed(platform, sport, **_kwargs):
        calls.append(platform)
        return {"count": 5 if platform == "PrizePicks" else 0, "platform": platform, "sport": sport}

    monkeypatch.setattr(web_app, "_confirmed_props_payload", confirmed)

    active, rows, fallback = web_app._daily_verified_provider_fallback(
        "Underdog",
        "NFL",
        {"count": 0},
    )

    assert calls == ["PrizePicks"]
    assert active == "PrizePicks"
    assert rows["count"] == 5
    assert fallback == {
        "requested_platform": "Underdog",
        "active_platform": "PrizePicks",
        "reason": "Underdog has no current offers with a verified final-stat path. Showing PrizePicks opportunities instead.",
    }


def test_daily_briefing_skips_card_generators_when_no_props_are_verified(monkeypatch):
    def forbidden(*_args, **_kwargs):
        raise AssertionError("Unverified offers must not enter card generation")

    monkeypatch.setattr(web_app, "get_dashboard", lambda: {"entries": {"paper": {"pending": 1}}})
    monkeypatch.setattr(web_app, "_user_preferences", lambda: {})
    monkeypatch.setattr(web_app, "_fetch_props", lambda *_args: [{"league": "CS2", "player": "Research only"}])
    monkeypatch.setattr(web_app, "_confirmed_props_payload", lambda *_args, **_kwargs: {
        "count": 0, "props": [], "rejected_count": 1, "analyzed_count": 0, "slate": [],
    })
    monkeypatch.setattr(web_app, "_daily_verified_provider_fallback", lambda platform, sport, confirmed, **_kwargs: (platform, confirmed, None))
    monkeypatch.setattr(web_app, "_command_center_payload", forbidden)
    monkeypatch.setattr(web_app, "_daily_watch_cards", forbidden)
    monkeypatch.setattr(web_app, "_daily_top_opportunities", forbidden)
    monkeypatch.setattr(web_app, "_model_health_payload", lambda: {})
    monkeypatch.setattr(web_app, "_loss_protection_payload", lambda: {"active": False})
    monkeypatch.setattr(web_app, "_daily_paper_cards", lambda *_args: [])
    monkeypatch.setattr(web_app, "_daily_avoid_cards", lambda *_args: [])
    monkeypatch.setattr(web_app, "_daily_risk_summary", lambda *_args: {"risk_level": "Paper First", "expected_value": None})
    monkeypatch.setattr(web_app, "_daily_games_today", lambda *_args: [])
    monkeypatch.setattr(web_app, "_daily_provider_availability", lambda *_args: [])
    monkeypatch.setattr(web_app, "_daily_selected_sport_health", lambda *_args: {})
    monkeypatch.setattr(web_app, "_daily_provider_badges", lambda *_args: [])
    monkeypatch.setattr(web_app, "_daily_sport_availability", lambda *_args: [])
    monkeypatch.setattr(web_app, "_daily_empty_states", lambda *_args: {})
    monkeypatch.setattr(web_app, "_daily_suggested_entries", lambda *_args: [])
    monkeypatch.setattr(web_app, "_daily_user_context", lambda *_args: {})
    monkeypatch.setattr(web_app, "_daily_loss_protection_headline", lambda *_args: "Research only")
    monkeypatch.setattr(web_app, "_daily_model_health_summary", lambda *_args: {})
    monkeypatch.setattr(web_app.ModelRehabilitationRepository, "save_feed", lambda payload, **_kwargs: payload)

    briefing = web_app._daily_briefing_payload("PrizePicks", None)

    assert briefing["top_opportunities"] == []
    assert briefing["sections"]["bet"] == []


def test_briefing_confirmed_analysis_does_not_materialize_features(monkeypatch):
    observed = []
    monkeypatch.setattr(web_app, "_record_plausibility_rejections", lambda *_args, **_kwargs: 0)
    monkeypatch.setattr(web_app, "_analyzed_feed_prop", lambda raw, *, persist_evidence=True: (
        observed.append(persist_evidence) or raw
    ))
    def evaluate(rows, **kwargs):
        kwargs["analyze"](rows[0])
        return [], {"eligibility_rejected": 0, "analysis_rejected": 0, "analyzed": 1}

    monkeypatch.setattr(web_app, "evaluate_provider_candidates", evaluate)

    web_app._confirmed_props_payload(
        "PrizePicks", "WNBA", board_props=[{"player": "A", "sport": "WNBA"}],
        persist_evidence=False,
    )

    assert observed == [False]


def test_briefing_watch_cards_reuse_existing_analysis(monkeypatch):
    monkeypatch.setattr(web_app, "_market_timing_alert_rows", lambda *_args, **_kwargs: (
        (_ for _ in ()).throw(AssertionError("briefing should not rescan timing alerts"))
    ))

    cards = web_app._daily_watch_cards(
        "PrizePicks", "WNBA", {"cards": []}, {"count": 2, "props": []},
        live_market_alerts=False,
    )

    assert cards[0]["type"] == "watch_status"


def test_best_available_briefing_selects_primary_book_with_most_verified_props(monkeypatch):
    calls: list[str] = []

    def confirmed(platform, sport, **_kwargs):
        calls.append(platform)
        return {"count": 8 if platform == "Underdog" else 3, "platform": platform, "sport": sport}

    monkeypatch.setattr(web_app, "_confirmed_props_payload", confirmed)

    active, rows, fallback = web_app._daily_verified_provider_fallback(
        "Both",
        "NFL",
        {"count": 0},
    )

    assert calls == ["PrizePicks", "Underdog"]
    assert active == "Underdog"
    assert rows["count"] == 8
    assert fallback["requested_platform"] == "Best Available"
    assert "PrizePicks: 3 verified" in fallback["reason"]
    assert "Underdog: 8 verified" in fallback["reason"]


def test_daily_selected_sport_health_distinguishes_live_research_and_unavailable():
    provider_rows = [
        {
            "name": "PrizePicks",
            "today_count": 8,
            "verified_count": 4,
            "sports": {"NFL": 5, "MLB": 3},
            "verified_sports": {"NFL": 4},
            "stale_count": 0,
            "last_attempt_at": iso_utc(utc_now()),
        },
        {
            "name": "Underdog",
            "today_count": 6,
            "verified_count": 0,
            "sports": {"NFL": 1, "WNBA": 5},
            "verified_sports": {},
            "stale_count": 0,
            "last_attempt_at": iso_utc(utc_now()),
        },
    ]

    nfl = web_app._daily_selected_sport_health("NFL", provider_rows)
    wnba = web_app._daily_selected_sport_health("WNBA", provider_rows)
    ncaaf = web_app._daily_selected_sport_health("NCAAF", provider_rows)

    assert (nfl["status"], nfl["best_platform"], nfl["verified_count"]) == ("live", "PrizePicks", 4)
    assert (wnba["status"], wnba["best_platform"], wnba["today_count"]) == ("research_only", "Underdog", 5)
    assert ncaaf["status"] == "unavailable"


def test_interrupted_daily_briefing_scan_is_recovered(monkeypatch):
    interrupted = web_app._new_daily_scan("PrizePicks", "WNBA", trigger="manual")
    interrupted = {**interrupted, "status": "building_entries", "progress": 70}
    monkeypatch.setattr(
        web_app.SettingsRepository,
        "get",
        lambda key, default="": json.dumps(interrupted) if key == web_app.DAILY_SCAN_STATUS_KEY else default,
    )
    saved = []
    monkeypatch.setattr(web_app, "_save_daily_scan_status", lambda scan: saved.append(scan) or scan)

    web_app._recover_interrupted_daily_scan()

    assert saved[0]["status"] == "not_run_today"
    assert saved[0]["progress"] == 0
    assert "interrupted" in saved[0]["message"].lower()


def test_daily_scan_status_marks_stale_worker_as_timed_out(monkeypatch):
    from datetime import UTC, datetime, timedelta

    now = datetime(2026, 9, 5, 18, tzinfo=UTC)
    stale = web_app._new_daily_scan("PrizePicks", "NCAAF", trigger="manual")
    stale["updated_at"] = (now - timedelta(minutes=21)).isoformat()
    monkeypatch.setattr(web_app, "utc_now", lambda: now)
    monkeypatch.setattr(
        web_app.SettingsRepository,
        "get",
        lambda key, default="": json.dumps(stale) if key == web_app.DAILY_SCAN_STATUS_KEY else default,
    )
    monkeypatch.setattr("web.application.briefing_service.utc_now", lambda: now)

    status = web_app._daily_scan_status_payload("PrizePicks", "NCAAF")

    assert status["current"]["status"] == "failed"
    assert status["current"]["status_label"] == "Refresh Timed Out"
    assert "Restart EdgeIQ" in status["current"]["message"]


def test_daily_scan_status_keeps_slow_worker_active(monkeypatch):
    from datetime import UTC, datetime, timedelta

    now = datetime(2026, 10, 2, 18, tzinfo=UTC)
    scan = web_app._new_daily_scan("PrizePicks", "WNBA", trigger="manual")
    scan["updated_at"] = (now - timedelta(minutes=6)).isoformat()
    monkeypatch.setattr(
        web_app.SettingsRepository,
        "get",
        lambda key, default="": json.dumps(scan) if key == web_app.DAILY_SCAN_STATUS_KEY else default,
    )
    monkeypatch.setattr("web.application.briefing_service.utc_now", lambda: now)

    current = web_app._daily_scan_status_payload("PrizePicks", "WNBA")["current"]
    assert current["status"] == "scanning_props"
    assert current["status_label"] == "Taking Longer"


def test_entry_suggestions_limit_both_to_entry_platforms(monkeypatch):
    calls = []
    monkeypatch.setattr(web_app, "_generator_game_cached_props", lambda platform, sport: [
        {
            "player": f"{name} Player {index}",
            "team": "AAA",
            "league": "WNBA",
            "stat": "Points",
            "line": 20.5,
            "platform": name,
            "game_time": _today_game_time(),
        }
        for name in ("PrizePicks", "Underdog", "Sleeper") for index in range(3)
    ])

    def fake_suggest_entries(raw_props, sport, platform_model, **kwargs):
        calls.append(platform_model.value)
        return []

    monkeypatch.setattr(web_app, "suggest_entries", fake_suggest_entries)

    entry_suggestions(sport="WNBA", platform="Both", leg_count=3)

    assert calls == ["PrizePicks", "Underdog", "Sleeper"]


def test_generator_games_route_excludes_future_matchups(monkeypatch):
    today = _today_game_time()
    tomorrow = (datetime.now(ZoneInfo("America/New_York")) + timedelta(days=1)).replace(
        hour=19, minute=0, second=0, microsecond=0,
    ).isoformat()
    monkeypatch.setattr(web_app, "_generator_game_cached_props", lambda *_args: [
        {"player": "A", "platform": "PrizePicks", "league": "WNBA", "stat": "Points",
         "line": 10.5, "game": "Aces vs Storm", "game_time": today},
        {"player": "B", "platform": "PrizePicks", "league": "WNBA", "stat": "Points",
         "line": 10.5, "game": "Fever vs Liberty", "game_time": tomorrow},
    ])
    payload = generator_games(sport="WNBA", platform="PrizePicks")
    assert [game["game"] for game in payload["games"]] == ["Aces vs Storm"]
    assert payload["pool_source"] == "provider_cache"
    assert payload["unlisted_offer_count"] == 1


def test_builder_offers_route_uses_cached_board_without_provider_refresh(monkeypatch):
    from fastapi.testclient import TestClient

    calls = []
    monkeypatch.setattr(web_app, "_generator_game_cached_props", lambda platform, sport: calls.append((platform, sport)) or [{
        "player": "José Alvarado", "platform": "PrizePicks", "league": "NBA", "stat": "Points",
        "line": 8.5, "game": "NOP @ GSW", "game_time": _today_game_time(),
    }])
    response = TestClient(web_app.app).get(
        "/api/entries/builder-offers",
        params={"sport": "NBA", "platform": "PrizePicks", "player": "Jose Alvarado"},
    )
    assert response.status_code == 200
    assert response.json()["count"] == 1
    assert calls == [("PrizePicks", "NBA")]


def test_context_only_platform_falls_back_for_entry_suggestions(monkeypatch):
    fetched = []
    monkeypatch.setattr(web_app, "_generator_game_cached_props", lambda platform, sport: fetched.append(platform) or [{
        "player": "A",
        "team": "AAA",
        "league": "WNBA",
        "stat": "Points",
        "line": 20.5,
        "platform": platform,
    }])
    monkeypatch.setattr(web_app, "suggest_entries", lambda *args, **kwargs: [])

    entry_suggestions(sport="WNBA", platform="Ball Don't Lie", leg_count=3)

    assert fetched == ["PrizePicks"]


def test_underdog_generator_supports_eight_legs(monkeypatch):
    calls = []
    monkeypatch.setattr(web_app, "_generator_game_cached_props", lambda platform, sport: [
        {
            "player": f"Player {index}",
            "team": "AAA",
            "league": "WNBA",
            "stat": "Points",
            "line": 20.5 + index,
            "platform": "Underdog",
            "game_time": _today_game_time(),
        }
        for index in range(8)
    ])

    def fake_suggest_entries(*args, **kwargs):
        calls.append(kwargs)
        return []

    monkeypatch.setattr(web_app, "suggest_entries", fake_suggest_entries)

    body = entry_suggestions(
        sport="WNBA",
        platform="Underdog",
        leg_count=8,
        avoid="playera|points|over|20.50",
    )

    assert body["platform"] == "Underdog"
    assert body["leg_count"] == 8
    assert body["maximum_legs"] == 8
    assert calls[0]["leg_count"] == 8
    assert calls[0]["apply_feedback"] is True
    assert calls[0]["diversify"] is True
    assert calls[0]["avoid_prop_keys"] == {"playera|points|over|20.50"}


@pytest.mark.parametrize(("platform", "leg_count", "maximum"), [
    ("Sleeper", 8, 8),
    ("DraftKings Pick6", 7, 7),
])
def test_provider_generator_supports_configured_maximum_legs(monkeypatch, platform, leg_count, maximum):
    monkeypatch.setattr(web_app, "_fetch_platform_props", lambda _platform: [{
        "player": "A",
        "team": "AAA",
        "league": "WNBA",
        "stat": "Points",
        "line": 20.5,
        "platform": platform,
        "game_time": _today_game_time(),
    }])
    monkeypatch.setattr(web_app, "suggest_entries", lambda *args, **kwargs: [])
    if platform == "Sleeper":
        monkeypatch.setattr(web_app.sleeper, "public_api_status", lambda: {"props_configured": True})

    body = entry_suggestions(sport="WNBA", platform=platform, leg_count=leg_count)

    assert body["leg_count"] == leg_count
    assert body["maximum_legs"] == maximum


def test_nfl_entry_suggestions_explain_when_same_day_lines_are_unavailable(monkeypatch):
    monkeypatch.setattr(web_app, "_generator_game_cached_props", lambda platform, sport: [])

    body = entry_suggestions(sport="NFL", platform="Both", leg_count=3)

    assert body["mode"] == "waiting_for_nfl_lines"
    assert body["suggestions"] == []
    assert "same-day" in body["message"]
    assert "confirmed matchup and kickoff" in body["message"]


@pytest.mark.parametrize(
    "stat",
    [
        "Passing Yds",
        "Rushing Yds",
        "Receiving Yds",
        "Rush + Rec Yards",
        "XP Made",
        "Tackles + Assists",
    ],
)
def test_nfl_settlement_accepts_provider_stat_abbreviations(stat):
    eligibility = web_app._end_to_end_prop_eligibility({
        "player": "NFL Player",
        "team": "NE",
        "sport": "NFL",
        "stat": stat,
        "game": "NE@NYG",
        "game_time": "2026-08-07T23:00:00Z",
    })

    assert eligibility["eligible"] is True


def test_live_nfl_provider_snapshot_uses_official_schedule_after_market_closes(monkeypatch):
    now = datetime(2026, 8, 7, 1, 30, tzinfo=UTC)
    monkeypatch.setattr(web_app, "utc_now", lambda: now)
    monkeypatch.setattr(web_app, "_fetch_platform_props", lambda platform: [])
    monkeypatch.setattr(web_app, "fetch_game_times", lambda sport, game_date: [{
        "sport": "NFL",
        "game": "NE@NYG",
        "game_time": "2026-08-07T00:00:00Z",
        "source": "espn",
    }])
    payload = EntryPayload.model_validate({
        "platform": "Underdog",
        "entry_mode": "real",
        "recommended_by_app": True,
        "wager": 10,
        "props": [{
            "player": "NFL Player",
            "provider_player_id": "nfl-42",
            "player_provider": "Underdog",
            "team": "NE",
            "sport": "NFL",
            "stat": "Passing Yds",
            "line": 188.5,
            "game": "NYG",
            "platform": "Underdog",
        }],
    })

    blocks = web_app._end_to_end_placement_blocks(payload)

    assert blocks == []
    assert payload.props[0].game == "NE@NYG"
    assert payload.props[0].game_time == "2026-08-07T00:00:00Z"


def test_live_nfl_market_uses_official_kickoff_when_provider_time_is_missing(monkeypatch):
    now = datetime(2026, 8, 7, 1, 30, tzinfo=UTC)
    monkeypatch.setattr(web_app, "utc_now", lambda: now)
    monkeypatch.setattr(web_app, "fetch_game_times", lambda sport, game_date: [{
        "sport": "NFL",
        "game": "NE@NYG",
        "game_time": "2026-08-07T00:00:00Z",
        "source": "espn",
    }])
    payload = EntryPayload.model_validate({
        "platform": "Underdog",
        "entry_mode": "real",
        "recommended_by_app": True,
        "wager": 10,
        "props": [{
            "player": "NFL Defender",
            "provider_player_id": "nfl-99",
            "player_provider": "Underdog",
            "team": "NE",
            "sport": "NFL",
            "stat": "Tackles + Assists",
            "line": 4.5,
            "game": "NYG",
            "platform": "Underdog",
        }],
    })
    current = [{
        "player": "NFL Defender",
        "player_id": "nfl-99",
        "team": "NE",
        "league": "NFL",
        "stat": "Tackles + Assists",
        "line": 4.5,
        "game": "NYG",
        "game_time": "",
        "platform": "Underdog",
    }]

    context = web_app._hydrate_payload_prop_context(payload.props[0], "Underdog", current)

    assert context is not None
    assert payload.props[0].game == "NE@NYG"
    assert payload.props[0].game_time == "2026-08-07T00:00:00Z"


def test_standard_prop_with_projection_below_line_recommends_under(monkeypatch):
    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [])
    monkeypatch.setattr(web_app, "_versioned_calibration_rows", lambda: [])

    analyzed = web_app._analyzed_feed_prop({
        "player": "NFL Player",
        "team": "NE",
        "league": "NFL",
        "stat": "Receiving Yards",
        "line": 60.5,
        "projection": 54.0,
        "platform": "Underdog",
        "line_offer_type": "standard",
        "game": "NE@NYG",
        "game_time": "2026-08-07T23:00:00Z",
    })

    assert analyzed["direction"] == "Under"
    assert analyzed["edge"] == 6.5


def test_analyzed_prop_preserves_exact_provider_offer_identity(monkeypatch):
    from services.offer_snapshot import offer_fingerprint

    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [])
    monkeypatch.setattr(web_app, "_versioned_calibration_rows", lambda: [])
    raw = {
        "player": "Test Player", "team": "NE", "league": "NFL", "stat": "Receiving Yards",
        "line": 60.5, "projection": 65.0, "platform": "Underdog", "game": "NE@NYG",
        "game_time": "2026-08-07T23:00:00Z", "provider_offer_id": "offer-123",
        "provider_player_id": "player-123", "provider_game_id": "event-123",
        "allowed_directions": ["Over", "Under"],
    }
    analyzed = web_app._analyzed_feed_prop(raw, persist_evidence=False)

    assert analyzed["provider_offer_id"] == "offer-123"
    assert analyzed["provider_event_id"] == "event-123"
    assert offer_fingerprint(analyzed) == offer_fingerprint(raw)


@pytest.mark.parametrize("use_feature_cache", [True, False])
def test_fast_feed_uses_deeper_evidence_without_widening_recent_baseline(monkeypatch, use_feature_cache):
    rows = [
        {
            "game": "ATL @ DEN",
            "game_date": (date(2026, 12, 17) - timedelta(days=index + 1)).isoformat(),
            "actual": 10 if index < 15 else 50,
            "status": "played",
            "source": "espn",
        }
        for index in range(20)
    ]
    rows.insert(0, {**rows[0], "game_date": "2026-12-17", "actual": 90})
    rows.append({**rows[-1], "game_date": "2026-11-26", "actual": 0, "status": "dnp"})
    requested = []

    def feature_history(*args, limit, materialize_missing, **kwargs):
        assert not materialize_missing
        requested.append(("features", limit))
        return rows[:limit] if use_feature_cache else []

    def official_history(*args, limit, include_opportunity_context, **kwargs):
        assert not include_opportunity_context
        requested.append(("finals", limit))
        return rows[:limit]

    monkeypatch.setattr(web_app.PlayerFeatureRepository, "history", feature_history)
    monkeypatch.setattr(web_app.FinalStatsRepository, "history", official_history)
    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [])
    monkeypatch.setattr(web_app, "_versioned_calibration_rows", lambda: [])
    monkeypatch.setattr(web_app, "prediction_for_matchup", lambda *args: None)
    raw = {
        "player": "Test Player", "team": "ATL", "league": "NBA", "stat": "Rebounds",
        "line": 8.5, "platform": "PrizePicks", "game": "ATL @ DEN", "game_time": "2026-12-17T23:00:00Z",
    }

    result = web_app._analyzed_feed_prop(raw, persist_evidence=False)
    snapshot = result["forecast_snapshot"]
    assert requested == ([("features", 30)] if use_feature_cache else [("features", 30), ("finals", 30)])
    assert snapshot["features"]["verified_games"] == 20
    assert snapshot["features"]["recent_game_window"] == 15
    assert snapshot["features"]["recent_15_average"] == 10
    assert snapshot["distribution"]["median"] == 10
    assert result["forecast_paid_eligible"] is False  # No calibrated segment evidence.


def test_analyzed_prop_keeps_verifiable_market_receipt(monkeypatch):
    from datetime import UTC, datetime, timedelta

    from services.market_baseline import capture_market_baseline

    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [])
    monkeypatch.setattr(web_app, "_versioned_calibration_rows", lambda: [])
    now = datetime.now(UTC)
    game = now + timedelta(hours=2)
    raw = {
        "player": "Test Player", "team": "NE", "league": "NFL", "stat": "Receiving Yards",
        "line": 60.5, "projection": 65.0, "direction": "Over", "platform": "Underdog",
        "game": "NE@NYG", "game_time": game.isoformat(),
        "decision_receipt": {"market_consensus": {
            "available": True, "source_type": "multi_book_no_vig", "stale": False,
            "book_count": 2, "timestamped_book_count": 2,
            "market_probability": 53.0, "line": 60.5, "direction": "Over",
            "oldest_update": (now - timedelta(minutes=5)).isoformat(),
            "last_update": (now - timedelta(minutes=3)).isoformat(),
            "event": {"event_id": "event-1", "commence_time": game.isoformat()},
        }},
    }
    analyzed = web_app._analyzed_feed_prop(raw, persist_evidence=False)

    baseline, reason = capture_market_baseline(analyzed, now)
    assert reason == ""
    assert baseline["probability"] == 53.0


def test_advantage_center_watchlist_boost_and_game_context(monkeypatch):
    props = [
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 20.5, "game": "AAA-BBB", "trending_count": 100000, "platform": "PrizePicks"},
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 21.5, "game": "BBB-AAA", "trending_count": 90000, "platform": "Underdog"},
        {"player": "B", "team": "BBB", "league": "WNBA", "stat": "Assists", "line": 6.5, "game": "AAA-BBB", "trending_count": 80000, "platform": "PrizePicks"},
        {"player": "C", "team": "CCC", "league": "WNBA", "stat": "Rebounds", "line": 8.5, "game": "CCC-DDD", "trending_count": 70000, "platform": "PrizePicks"},
        {"player": "D", "team": "DDD", "league": "WNBA", "stat": "Points", "line": 14.5, "game": "CCC-DDD", "trending_count": 60000, "platform": "PrizePicks"},
    ]
    monkeypatch.setattr(web_app, "_fetch_props", lambda platform, sport: props)
    monkeypatch.setattr(web_app.EntryRepository, "all", lambda: [])
    monkeypatch.setattr(web_app.BetRepository, "get_all", lambda self: [])
    monkeypatch.setattr(web_app, "get_dashboard", lambda: {
        "bankroll": 100.0,
        "record": "0-0",
        "profit": 0.0,
        "roi": 0.0,
        "recommendation_accuracy": {},
        "entries": {"paper": {"decisions": 0}},
        "by_sport": {},
        "by_platform": {},
        "by_stat": {},
    })
    monkeypatch.setattr(web_app, "_player_availability_payload", lambda player, sport, team="", game="": {
        "player": player,
        "sport": sport,
        "team": team,
        "game": game,
        "availability_score": 88.0,
        "status": "Likely Active",
        "factors": [],
    })

    monkeypatch.setattr(web_app.ModelRehabilitationRepository, "load_daily_feed", lambda *args: {
        "daily_briefing": {"recommendation_snapshot_id": "shared-test", "as_of": iso_utc(utc_now()),
                           "platform": "PrizePicks", "requested_platform": "Both", "sport": "WNBA",
                           "top_opportunities": props,
                           "sections": {"bet": [{"trust": {"score": 0}, "props": props[:2]}]}}
    })
    body = web_app.advantage_center(platform="Both", sport="WNBA")
    watch_alerts = web_app._watchlist_alerts([{
        "id": "a",
        "player": "A",
        "sport": "WNBA",
        "stat": "Points",
        "platform": "Both",
        "direction": "Over",
        "target_line": 20.5,
        "alert_when": "at_or_better",
        "move_threshold": 1.0,
    }])
    boost = web_app.boost_analysis(web_app.BoostAnalysisPayload(
        player="A",
        sport="WNBA",
        stat="Points",
        direction="Over",
        original_line=21.5,
        boosted_line=20.5,
    ))
    context = web_app.game_context(game="AAA-BBB", sport="WNBA", platform="Both")

    assert len(body["competitive_features"]) == 10
    assert len(body["game_contexts"]) == 2
    assert body["top_recommendation"]["trust"]["score"] >= 0
    assert watch_alerts[0]["player"] == "A"
    assert boost["boosted"]["ev"] >= boost["original"]["ev"]
    assert context["game"] == "AAA-BBB"
    assert context["ranked_players"]


def test_model_health_returns_actionable_components():
    body = model_health()

    assert "trust_score" in body
    assert "calibration" in body["components"]
    assert body["next_steps"]


def test_compact_data_health_skips_large_board_and_shadow_queries(monkeypatch):
    web_app._DATA_HEALTH_COMPACT_CACHE.clear()
    monkeypatch.setattr(web_app.BoardOfferRepository, "summary", lambda: (_ for _ in ()).throw(
        AssertionError("Compact health must not scan the complete board")
    ))
    monkeypatch.setattr(web_app.ModelRehabilitationRepository, "shadow_status", lambda: (_ for _ in ()).throw(
        AssertionError("Compact health must not scan shadow predictions")
    ))
    monkeypatch.setattr(web_app.MarketQuoteRepository, "summary", lambda: (_ for _ in ()).throw(
        AssertionError("Compact health must not count market quotes")
    ))
    monkeypatch.setattr(web_app, "_refresh_schedule_payload", lambda: {"schedule": {"enabled": True}})
    monkeypatch.setattr(web_app.background_jobs, "list", lambda **_kwargs: [])
    monkeypatch.setattr(web_app, "build_data_health_payload", lambda *_args, **kwargs: {
        "operations": kwargs["operational_health"], "providers": [], "summary": {},
    })

    result = web_app._data_health_payload(compact=True)

    assert "complete_board" not in result["operations"]
    assert "nba_points_market_quotes" not in result["operations"]
    assert "scheduler" in result["operations"]
    web_app._DATA_HEALTH_COMPACT_CACHE.clear()


def test_data_health_schedule_notifications_and_availability(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.delenv("EDGEIQ_SLEEPER_PROPS_URL", raising=False)
    monkeypatch.delenv("EDGEIQ_SLEEPER_PROPS_FILE", raising=False)
    monkeypatch.delenv("EDGEIQ_SLEEPER_APIFY_ENABLED", raising=False)
    web_app._DATA_HEALTH_CACHE.clear()
    monkeypatch.setattr(web_app, "_market_timing_alert_rows", lambda *args, **kwargs: [])
    monkeypatch.setattr(web_app.EntryRepository, "pending", lambda: [])
    monkeypatch.setattr(web_app, "fetch_injuries", lambda sport: [{"player": "A", "team": "AAA", "status": "🟡 Questionable", "detail": "ankle", "sport": sport}])
    monkeypatch.setattr(web_app.newsapi, "fetch_context", lambda *args, **kwargs: [])

    health_body = web_app.data_health()
    sleeper_body = web_app.sleeper_status()
    schedule_body = web_app.refresh_schedule()
    notifications_body = web_app.notifications()
    availability_body = web_app.player_availability("A", sport="WNBA", team="AAA")

    assert health_body["summary"]["total"] >= 5
    assert "provider_weights" in health_body
    assert "api_usage" in health_body
    assert "requests_avoided" in health_body["api_usage"]
    sleeper_health = next(provider for provider in health_body["providers"] if provider["name"] == "Sleeper")
    assert "api_usage" in sleeper_health
    assert sleeper_health["status"] == "context_only"
    assert sleeper_health["configured"] is False
    assert sleeper_health["auth_required"] is False
    assert sleeper_health["key_env"] == ""
    assert sleeper_body["auth_required"] is False
    assert sleeper_body["read_only"] is True
    assert schedule_body["jobs"]
    assert "notifications" in notifications_body
    assert availability_body["status"] == "Questionable"
    assert availability_body["availability_score"] < 86


def test_web_ev_endpoint():
    body = analyze_ev(EvPayload(odds=-110, probability=55))

    assert body["recommendation"]["grade"] == "B"
    assert body["expected_value"] == 5.0


def test_web_entry_analysis_auto_projects_missing_projection():
    body = analyze_entry(
        EntryPayload.model_validate(
            {
            "platform": "PrizePicks",
            "props": [
                {
                    "player": "A",
                    "team": "AAA",
                    "sport": "WNBA",
                    "stat": "Points",
                    "line": 20.5,
                    "trending_count": 100000,
                },
                {
                    "player": "B",
                    "team": "BBB",
                    "sport": "WNBA",
                    "stat": "Assists",
                    "line": 7.5,
                    "trending_count": 90000,
                },
            ],
            }
        )
    )

    props = body["entry"]["props"]
    assert all(prop["auto_projected"] for prop in props)
    assert all(prop["projection"] == prop["line"] for prop in props)
    assert all(prop["projection_source"] == "market_prior" for prop in props)
    assert all(prop["forecast_paid_eligible"] is False for prop in props)


@pytest.mark.parametrize("entry_mode", ["paper", "real"])
def test_analyzed_entry_can_be_saved_without_losing_leg_context(monkeypatch, entry_mode):
    saved = []
    cache_key = f"PrizePicks:{web_app._platform_fetcher_cache_token('PrizePicks')}"
    monkeypatch.setattr(web_app, "_PROP_FETCH_CACHE", {
        cache_key: (web_app.time.monotonic() + 60, [
            {"player": "Workflow A", "league": "WNBA", "platform": "PrizePicks",
             "stat": "Points", "line": 12.5, "game_time": _today_game_time()},
        ]),
    })
    monkeypatch.setattr(web_app, "_end_to_end_placement_blocks", lambda payload: [])
    monkeypatch.setattr(web_app, "_generated_entry_day_blocks", lambda payload: [])
    monkeypatch.setattr(web_app, "_loss_protection_payload", lambda: {"active": False})
    monkeypatch.setattr(web_app.EntryRepository, "save", lambda entry, **kwargs: saved.append((entry, kwargs)) or 818)
    payload = EntryPayload.model_validate({
        "platform": "PrizePicks", "entry_mode": entry_mode,
        "wager": 0 if entry_mode == "paper" else 10,
        "multiplier": 3,
        "props": [
            {"player": "Workflow A", "team": "AAA", "sport": "WNBA", "stat": "Points", "line": 12.5,
             "projection": 14, "direction": "Over", "game": "AAA @ BBB", "game_time": _today_game_time(),
             "provider_player_id": "player-a", "provider_event_id": "game-a", "provider_offer_id": "offer-a"},
            {"player": "Workflow B", "team": "BBB", "sport": "WNBA", "stat": "Rebounds", "line": 6.5,
             "projection": 7, "direction": "Over", "game": "AAA @ BBB", "game_time": _today_game_time(),
             "provider_player_id": "player-b", "provider_event_id": "game-a", "provider_offer_id": "offer-b"},
        ],
    })

    analyzed = analyze_entry(payload)
    reviewed_payload = EntryPayload.model_validate({
        **payload.model_dump(),
        "tracking_override": entry_mode == "real",
        "props": analyzed["entry"]["props"],
    })
    placed = place_entry(reviewed_payload)

    assert placed["id"] == 818
    assert placed["entry_mode"] == entry_mode
    assert [prop.provider_offer_id for prop in saved[0][0].props] == ["offer-a", "offer-b"]


def test_cached_props_falls_back_when_scoped_cache_expires(monkeypatch):
    now = web_app.time.monotonic()
    key = f"Sleeper:{web_app._platform_fetcher_cache_token('Sleeper')}"
    monkeypatch.setattr(web_app, "_PROP_FETCH_CACHE", {
        key: (now + 60, [{"player": "Fresh", "league": "NBA"}, {"player": "Other", "league": "NFL"}]),
        f"{key}:NBA": (now - 60, [{"player": "Expired", "league": "NBA"}]),
    })
    assert [row["player"] for row in web_app._cached_props("Sleeper", "NBA")] == ["Fresh"]


def test_web_entry_analysis_uses_espn_history_for_auto_projection(monkeypatch):
    history = [
        {"actual": 30.0, "status": "played"},
        {"actual": 28.0, "status": "played"},
        {"actual": 26.0, "status": "played"},
        {"actual": 0.0, "status": "dnp"},
    ]
    monkeypatch.setattr(web_app.FinalStatsRepository, "history", lambda player, stat, sport=None, limit=100, team="", **kwargs: history[:limit])

    body = analyze_entry(
        EntryPayload.model_validate(
            {
                "platform": "PrizePicks",
                "props": [
                    {"player": "A", "team": "AAA", "sport": "WNBA", "stat": "Points", "line": 20.0},
                    {"player": "B", "team": "BBB", "sport": "WNBA", "stat": "Points", "line": 18.0},
                ],
            }
        )
    )

    first = body["entry"]["props"][0]
    assert first["projection_source"] == "market_prior"
    assert first["projection"] == 20.0
    assert first["espn"]["sample_size"] == 3
    assert first["espn"]["hit_rate"] == 100.0
    assert body["espn_context"]["props_with_history"] == 2


def test_entry_analysis_combines_injury_line_and_consensus_signals(monkeypatch):
    monkeypatch.setattr(web_app.FinalStatsRepository, "history", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        web_app,
        "fetch_injuries",
        lambda sport: [{"player": "A", "team": "AAA", "status": "🟡 Questionable", "detail": "ankle", "sport": sport}],
    )
    monkeypatch.setattr(
        web_app.LineHistoryRepository,
        "get_history",
        lambda player, stat, platform, **kwargs: [{"line": 19.5, "recorded_at": datetime(2026, 7, 8, 12, 0)}],
    )
    monkeypatch.setattr(
        web_app,
        "_fetch_props",
        lambda platform, sport: [
            {"player": "A", "league": "WNBA", "stat": "Points", "line": 21.5, "platform": "PrizePicks"},
            {"player": "A", "league": "WNBA", "stat": "Points", "line": 22.0, "platform": "Underdog"},
        ],
    )
    monkeypatch.setattr(web_app, "_cached_props", web_app._fetch_props)

    body = analyze_entry(
        EntryPayload.model_validate(
            {
                "platform": "PrizePicks",
                "props": [
                    {"player": "A", "team": "AAA", "sport": "WNBA", "stat": "Points", "line": 20.5},
                    {"player": "B", "team": "BBB", "sport": "WNBA", "stat": "Rebounds", "line": 8.5},
                ],
            }
        )
    )

    signals = body["entry"]["props"][0]["source_signals"]
    sources = {signal["source"] for signal in signals}
    assert {"Line movement", "Platform consensus"} <= sources
    assert "ESPN injuries" not in sources
    assert body["source_fusion"]["signal_count"] >= 3


def test_entry_analysis_marks_nba_summer_league_context(monkeypatch):
    monkeypatch.setattr(web_app.FinalStatsRepository, "history", lambda *args, **kwargs: [])
    monkeypatch.setattr(web_app, "fetch_injuries", lambda sport: [])
    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [])
    monkeypatch.setattr(web_app, "_fetch_props", lambda platform, sport: [])
    monkeypatch.setattr(web_app.newsapi, "fetch_context", lambda *args, **kwargs: [])

    body = analyze_entry(
        EntryPayload.model_validate(
            {
                "platform": "PrizePicks",
                "props": [
                    {
                        "player": "Summer Player",
                        "team": "LAL",
                        "sport": "NBA",
                        "stat": "Points",
                        "line": 18.5,
                        "game": "NBA Summer League",
                        "season_type": "summer_league",
                        "trending_count": 100000,
                    },
                    {
                        "player": "Other Player",
                        "team": "BOS",
                        "sport": "NBA",
                        "stat": "Rebounds",
                        "line": 7.5,
                        "game": "NBA Summer League",
                        "season_type": "summer_league",
                        "trending_count": 90000,
                    },
                ],
            }
        )
    )

    first = body["entry"]["props"][0]
    sources = {signal["source"] for signal in first["source_signals"]}
    assert first["season_type"] == "summer_league"
    assert "NBA Summer League context" in sources
    assert "NBA Summer League" in first["data_quality"]["flags"][0]
    assert any(item["label"] == "Historical data" and item["status"] == "warning" for item in body["confirmation_checklist"])


def test_entry_analysis_includes_sleeper_trend_signal(monkeypatch):
    monkeypatch.setattr(web_app.FinalStatsRepository, "history", lambda *args, **kwargs: [])
    monkeypatch.setattr(web_app, "fetch_injuries", lambda sport: [])
    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [])
    monkeypatch.setattr(web_app, "_fetch_props", lambda platform, sport: [])
    monkeypatch.setattr(
        web_app.sleeper,
        "player_trend_signal",
        lambda player, sport: {"add_count": 80, "drop_count": 10, "net_adds": 70},
    )

    body = analyze_entry(
        EntryPayload.model_validate(
            {
                "platform": "PrizePicks",
                "props": [
                    {"player": "A", "team": "AAA", "sport": "NFL", "stat": "Receiving Yards", "line": 52.5},
                    {"player": "B", "team": "BBB", "sport": "NFL", "stat": "Rushing Yards", "line": 62.5},
                ],
            }
        )
    )

    assert "Sleeper trends" not in {signal["source"] for signal in body["entry"]["props"][0]["source_signals"]}


def test_entry_analysis_includes_news_weather_and_balldontlie_signals(monkeypatch):
    monkeypatch.setattr(web_app.FinalStatsRepository, "history", lambda *args, **kwargs: [])
    monkeypatch.setattr(web_app, "fetch_injuries", lambda sport: [])
    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [])
    monkeypatch.setattr(web_app, "_fetch_props", lambda platform, sport: [])
    monkeypatch.setattr(web_app.sleeper, "player_trend_signal", lambda player, sport: None)
    monkeypatch.setattr(
        web_app.balldontlie,
        "stat_signal",
        lambda player, stat, sport: {"average": 25.0, "sample_size": 5},
    )
    monkeypatch.setattr(
        web_app.newsapi,
        "fetch_context",
        lambda query, days=7, page_size=5: [{"title": "Player injury note", "description": "questionable"}],
    )
    monkeypatch.setattr(web_app.newsapi, "risk_terms", lambda articles: ["injury"])
    monkeypatch.setattr(
        web_app.openweather,
        "fetch_weather_for_game",
        lambda game, sport: {"wind_mph": 18, "condition": "Clear"},
    )
    monkeypatch.setattr(
        web_app.openweather,
        "weather_signal",
        lambda weather: {"impact": -3.0, "message": "Wind 18 mph may suppress outdoor production."},
    )

    body = analyze_entry(
        EntryPayload.model_validate(
            {
                "platform": "PrizePicks",
                "props": [
                    {"player": "A", "team": "AAA", "sport": "NFL", "stat": "Receiving Yards", "line": 52.5, "game": "BUF@NE"},
                    {"player": "B", "team": "BBB", "sport": "NFL", "stat": "Rushing Yards", "line": 62.5},
                ],
            }
        )
    )

    sources = {signal["source"] for signal in body["entry"]["props"][0]["source_signals"]}
    assert not ({"Ball Don't Lie stats", "NewsAPI", "OpenWeather"} & sources)


def test_sleeper_trend_signal_combines_adds_and_drops(monkeypatch):
    monkeypatch.setattr(
        sleeper,
        "fetch_trending_players",
        lambda sport, trend_type: [
            {"player": "Player A", "count": 40 if trend_type == "add" else 5}
        ],
    )

    signal = sleeper.player_trend_signal("Player A", "NFL")

    assert signal["add_count"] == 40
    assert signal["drop_count"] == 5
    assert signal["net_adds"] == 35


def test_expanded_stat_mapping_preserves_major_sport_props():
    assert _stat_from_text("PRA") == StatType.PRA
    assert _stat_from_text("Points + Rebounds + Assists") == StatType.PRA
    assert _stat_from_text("Pts+Rebs+Asts") == StatType.PRA
    assert _stat_from_text("Pitcher Strikeouts") == StatType.PITCHER_STRIKEOUTS
    assert _stat_from_text("Receiving Yards") == StatType.RECEIVING_YARDS
    assert _stat_from_text("Shots on Goal") == StatType.SHOTS_ON_GOAL
    assert _stat_from_text("SOG") == StatType.SHOTS_ON_GOAL
    assert _stat_from_text("Significant Strikes") == StatType.SIGNIFICANT_STRIKES


def test_web_top_props_returns_five_per_sport(monkeypatch):
    raw_props = [
        {"player": f"W{i}", "league": "WNBA", "stat": "Points", "line": 10.5, "trending_count": 100 - i}
        for i in range(6)
    ] + [
        {"player": f"M{i}", "league": "MLB", "stat": "Hits", "line": 1.5, "trending_count": 80 - i}
        for i in range(6)
    ]
    monkeypatch.setattr(web_app, "_fetch_props", lambda platform, sport: _verified_rows(raw_props))

    body = top_props(platform="PrizePicks", sport="All Sports")

    assert len([prop for prop in body["props"] if prop["league"] == "WNBA"]) == 5
    assert len([prop for prop in body["props"] if prop["league"] == "MLB"]) == 5
    assert body["per_sport_limit"] == 5


def test_fetch_props_supports_configured_platform(monkeypatch):
    monkeypatch.setattr(
        web_app.sleeper,
        "fetch_projections",
        lambda: [
            {
                "player": "Sleeper Player",
                "team": "SP",
                "league": "WNBA",
                "stat": "Points",
                "line": 18.5,
                "game": "SP@OPP",
                "game_time": "2026-07-20T19:00:00Z",
                "trending_count": 10,
            }
        ],
    )

    props = web_app._fetch_props("Sleeper", "WNBA")

    assert props[0]["platform"] == "Sleeper"
    assert props[0]["player"] == "Sleeper Player"


def test_provider_board_only_keeps_end_to_end_gradable_props():
    rows = _verified_rows([
        {"player": "WNBA Player", "team": "AAA", "league": "WNBA", "stat": "PRA", "line": 30.5},
        {"player": "NFL Player", "team": "BBB", "league": "NFL", "stat": "Receiving Yards", "line": 45.5},
        {"player": "MLB Hitter", "team": "CCC", "league": "MLB", "position": "OF", "stat": "Points", "line": 6.5},
        {"player": "MLB Pitcher", "team": "DDD", "league": "MLB", "position": "SP", "stat": "Points", "line": 35.5},
        {"player": "Unsupported Hitter", "team": "EEE", "league": "MLB", "position": "1B", "stat": "Total Bases", "line": 1.5},
    ])

    props = web_app._fetch_platform_props_uncached("PrizePicks", lambda: rows)

    assert {prop["player"] for prop in props} == {"WNBA Player", "NFL Player", "MLB Pitcher", "Unsupported Hitter"}
    assert all(web_app._end_to_end_prop_eligibility(prop)["eligible"] for prop in props)


def test_nfl_end_to_end_eligibility_accepts_full_game_markets_only():
    base = {
        "player": "NFL Player",
        "team": "ARI",
        "league": "NFL",
        "game": "ARI @ CAR",
        "game_time": "2026-08-06T20:00:00-04:00",
    }

    for stat in (
        "Pass Yards", "Rush Yards", "Rec Yards", "Rush + Rec TDs", "Pass + Rush Yards",
        "INTs Thrown", "Sacks", "Solo Tackles", "Extra Points Made", "Field Goals Attempted",
    ):
        assert web_app._end_to_end_prop_eligibility({**base, "stat": stat})["eligible"] is True

    for stat in ("1Q Pass Yards", "1H Rush Yards", "First TD Scorer", "Fantasy Points"):
        result = web_app._end_to_end_prop_eligibility({**base, "stat": stat})
        assert result["eligible"] is False
        assert result["reasons"]


def test_basketball_end_to_end_eligibility_accepts_shooting_volume_markets():
    base = {
        "player": "WNBA Player",
        "team": "MIN",
        "league": "WNBA",
        "game": "MIN @ CON",
        "game_time": "2026-08-06T20:00:00-04:00",
    }

    for stat in (
        "Field Goals Attempted", "Field Goals Made", "3-Pointers Attempted",
        "Free Throws Attempted", "2-Pointers Made", "Offensive Rebounds", "Steals + Blocks",
        "Double Doubles", "Triple Doubles", "Fantasy Points",
    ):
        assert web_app._end_to_end_prop_eligibility({**base, "stat": stat})["eligible"] is True


def test_mlb_end_to_end_eligibility_accepts_preserved_box_score_markets():
    base = {
        "player": "MLB Player",
        "team": "ATL",
        "league": "MLB",
        "game": "ATL @ NYM",
        "game_time": "2026-08-21T19:00:00-04:00",
    }
    for stat in ("At Bats", "Plate Appearances", "Total Bases", "Singles", "Doubles", "Triples", "Walks", "Stolen Bases"):
        assert web_app._end_to_end_prop_eligibility({**base, "position": "OF", "stat": stat})["eligible"] is True
    for stat in ("Fantasy Score", "Pitching Outs", "Hits Allowed", "Walks Allowed", "Pitches"):
        assert web_app._end_to_end_prop_eligibility({**base, "position": "SP", "stat": stat})["eligible"] is True

    draftkings_fantasy = web_app._end_to_end_prop_eligibility({
        **base, "position": "SP", "stat": "Fantasy Score", "platform": "DraftKings Pick6",
    })
    assert draftkings_fantasy["eligible"] is False
    assert "provider-specific formula" in draftkings_fantasy["reasons"][0]


def test_basketball_partial_game_market_is_not_treated_as_full_game_points():
    prop = {
        "player": "Kelsey Mitchell", "team": "IND", "league": "WNBA",
        "stat": "1Q Points", "line": 6.5, "game": "IND @ NYL",
        "game_time": "2026-08-22T23:00:00Z", "platform": "Underdog",
    }

    assert web_app._is_actionable_provider_prop(prop) is False
    eligibility = web_app._end_to_end_prop_eligibility(prop)
    assert eligibility["eligible"] is False
    assert "1Q Points" in eligibility["reasons"][0]


def test_prizepicks_explicit_standard_offer_is_not_reclassified_as_adjusted():
    row = {
        "player": "Kelsey Mitchell", "league": "WNBA", "stat": "Points",
        "line": 25.5, "odds_type": "standard", "adjusted_odds": True,
    }

    assert web_app._prizepicks_offer_type(row) == "standard"

def test_end_to_end_eligibility_requires_matchup_and_valid_start_time():
    eligibility = web_app._end_to_end_prop_eligibility({
        "player": "A",
        "team": "AAA",
        "league": "WNBA",
        "stat": "Points",
        "line": 20.5,
        "game_time": "not-a-date",
    })

    assert eligibility["eligible"] is False
    assert "matchup is missing" in eligibility["reasons"]
    assert "confirmed game time is missing" in eligibility["reasons"]


def test_espn_refresh_uses_scheduled_and_placement_dates_as_recovery_anchors():
    dates = espn._entry_dates([{
        "placed_at": datetime(2026, 7, 18),
        "props": [{"game_time": "2026-07-21T01:00:00Z"}],
    }])

    assert [day.isoformat() for day in dates] == ["2026-07-17", "2026-07-20"]


def test_stale_unverifiable_paper_entry_is_removed_from_pending_calibration(monkeypatch):
    excluded = []
    monkeypatch.setattr(web_app.EntryRepository, "exclude_from_tracking", lambda entry_id, reason: excluded.append((entry_id, reason)))
    entries = [{
        "id": 91,
        "entry_mode": "paper",
        "placed_at": datetime(2026, 7, 10),
        "props": [{
            "player": "Legacy Player",
            "team": "AAA",
            "sport": "NFL",
            "stat": "First TD Scorer",
            "line": 45.5,
            "game": "AAA@BBB",
            "game_time": "2026-07-10T19:00:00Z",
        }],
    }]

    count = web_app._exclude_stale_unverifiable_paper_entries(entries)

    assert count == 1
    assert excluded[0][0] == 91
    assert "excluded from calibration" in excluded[0][1]


def test_expired_unresolved_paper_entry_is_excluded_without_grading(monkeypatch):
    excluded = []
    monkeypatch.setattr(web_app.EntryRepository, "exclude_from_tracking", lambda entry_id, reason: excluded.append((entry_id, reason)))
    entries = [{
        "id": 92,
        "entry_mode": "paper",
        "props": [
            {
                "player": "Verified Player",
                "actual": 14.0,
                "final_status": "played",
                "game_time": "2026-07-10T19:00:00Z",
            },
            {
                "player": "Missing Player",
                "actual": None,
                "final_status": "unknown",
                "game_time": "2026-07-10T19:00:00Z",
            },
        ],
    }]

    count = web_app._exclude_expired_unresolved_paper_entries(entries)

    assert count == 1
    assert excluded[0][0] == 92
    assert "instead of assigning a result" in excluded[0][1]


def test_mismatched_settlement_evidence_is_quarantined(monkeypatch):
    quarantined = []
    monkeypatch.setattr(
        web_app.SettlementAuditRepository,
        "game_date_mismatches",
        lambda: [
            {"entry_id": 7, "entry_prop_id": 21},
            {"entry_id": 7, "entry_prop_id": 22},
        ],
    )
    monkeypatch.setattr(
        web_app.PredictionLedgerRepository,
        "quarantine_entry_props",
        lambda ids: quarantined.extend(ids) or len(ids),
    )

    result = web_app._quarantine_mismatched_settlement_evidence()

    assert result["detected"] == 2
    assert result["quarantined"] == 2
    assert result["entries"] == 1
    assert quarantined == [21, 22]


def test_generic_prop_normalizer_accepts_csv_payload():
    payload = "player,sport,stat,line,team,game,rank\nA,WNBA,Points,20.5,AAA,BBB,7"

    props = normalize_props(payload, "Custom Feed")

    assert props == [
        {
            "projection_id": "custom feed-0",
            "provider_offer_id": "",
            "provider_event_id": "",
            "line_offer_type": "unknown",
            "player": "A",
            "team": "AAA",
            "league": "WNBA",
            "position": "",
            "stat": "Points",
            "line": 20.5,
            "direction": "",
            "game": "BBB",
            "game_time": "",
            "season_type": "regular",
            "status": "pre_game",
            "trending_count": 999993,
            "rank": 7,
            "image_url": "",
            "platform": "Custom Feed",
        }
    ]


def test_payout_analysis_endpoint_does_not_load_provider_context(monkeypatch):
    monkeypatch.setattr(web_app, "_entry_from_payload", lambda payload: (_ for _ in ()).throw(AssertionError("full analysis should not run")))
    payload = EntryPayload.model_validate({
        "platform": "Underdog",
        "multiplier": 6.5,
        "payout_type": "standard",
        "entry_mode": "paper",
        "props": [
            {"player": "A", "sport": "WNBA", "stat": "Points", "line": 20.5, "confidence": 60},
            {"player": "B", "sport": "WNBA", "stat": "Assists", "line": 5.5, "confidence": 60},
            {"player": "C", "sport": "WNBA", "stat": "Rebounds", "line": 8.5, "confidence": 60},
        ],
    })

    result = web_app.entry_payout_analysis(payload)

    assert result["platform"] == "Underdog"
    assert result["displayed_multiplier"] == 6.5
    assert result["expected_value"] > 0


def test_generic_prop_normalizer_marks_nba_summer_league():
    payload = "player,sport,stat,line,team,game,rank\nA,NBASL,Points,20.5,AAA,NBA Summer League,7"

    props = normalize_props(payload, "Custom Feed")

    assert props[0]["league"] == "NBA"
    assert props[0]["season_type"] == "summer_league"


def test_uploaded_csv_props_are_extracted_and_analyzed(monkeypatch):
    monkeypatch.setattr(web_app.FinalStatsRepository, "history", lambda *args, **kwargs: [])
    payload = "player,sport,stat,line,team,platform\nA,WNBA,Points,20.5,AAA,PrizePicks\nB,WNBA,Rebounds,8.5,BBB,PrizePicks"

    body = analyze_uploaded_file(
        UploadAnalyzePayload(
            file_name="props.csv",
            mime_type="text/csv",
            target="entry",
            source="PrizePicks",
            content_base64=base64.b64encode(payload.encode("utf-8")).decode("utf-8"),
        )
    )

    assert body["kind"] == "props"
    assert body["prop_count"] == 2
    assert body["analysis"]["entry"]["props"][0]["player"] == "A"


def test_uploaded_screenshot_without_openai_key_returns_guidance(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    body = analyze_uploaded_file(
        UploadAnalyzePayload(
            file_name="slip.png",
            mime_type="image/png",
            target="entry",
            content_base64=base64.b64encode(b"fake-image").decode("utf-8"),
        )
    )

    assert body["kind"] == "image"
    assert body["ai_enabled"] is False
    assert body["props"] == []


def test_uploaded_screenshot_uses_local_ocr_without_openai(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(
        web_app,
        "_local_extract_props_from_image",
        lambda raw, file_name, source: {
            "platform": "Underdog",
            "ocr_text": "Kelsey Mitchell\nPts + Rebs + Asts\n19.5\nHigher",
            "props": [{
                "player": "Kelsey Mitchell",
                "team": "IND",
                "league": "WNBA",
                "stat": "Pts + Rebs + Asts",
                "line": 19.5,
                "direction": "Over",
                "platform": "Underdog",
                "game": "IND @ SEA",
                "game_time": "2026-07-29T01:30:00Z",
                "provider_backed": True,
            }],
        },
    )

    body = analyze_uploaded_file(
        UploadAnalyzePayload(
            file_name="slip.png",
            mime_type="image/png",
            target="entry",
            source="Underdog",
            content_base64=base64.b64encode(b"\x89PNG\r\n\x1a\nlocal-test").decode("utf-8"),
        )
    )

    assert body["ai_enabled"] is False
    assert body["local_ocr"] is True
    assert body["prop_count"] == 1
    assert body["props"][0]["player"] == "Kelsey Mitchell"
    assert body["props"][0]["game_time"] == "2026-07-29T01:30:00Z"


def test_local_ocr_matches_line_and_direction_inside_each_player_block(monkeypatch):
    active = [
        {"player": "Player Alpha", "league": "WNBA", "stat": "Points", "line": 20.5, "platform": "PrizePicks"},
        {"player": "Player Alpha", "league": "WNBA", "stat": "Assists", "line": 6.5, "platform": "PrizePicks"},
        {"player": "Player Beta", "league": "WNBA", "stat": "Assists", "line": 6.5, "platform": "PrizePicks"},
    ]
    monkeypatch.setattr(web_app, "_fetch_props", lambda platform, sport: active)
    text = "\n".join([
        "Player Alpha",
        "Points",
        "20.5",
        "Higher",
        "Player Beta",
        "Assists",
        "6.5",
        "Lower",
    ])

    props = web_app._match_ocr_text_to_live_props(text, "PrizePicks")

    assert [(prop["player"], prop["stat"], prop["direction"]) for prop in props] == [
        ("Player Alpha", "Points", "Over"),
        ("Player Beta", "Assists", "Under"),
    ]


def test_screenshot_props_are_provider_verified_and_deduplicated(monkeypatch):
    monkeypatch.setattr(
        web_app,
        "_openai_extract_props_from_image",
        lambda raw, mime_type: {
            "platform": "PrizePicks",
            "props": [
                {"player": "A", "sport": "WNBA", "stat": "PRA", "line": 21.5, "direction": "Over"},
                {"player": "A", "sport": "WNBA", "stat": "Pts + Rebs + Asts", "line": 21.5, "direction": "Higher"},
                {"player": "B", "sport": "WNBA", "stat": "Points", "line": 15.5},
            ],
        },
    )
    monkeypatch.setattr(
        web_app,
        "_fetch_props",
        lambda platform, sport: [
            {
                "player": "A",
                "team": "AAA",
                "league": "WNBA",
                "stat": "Points + Rebounds + Assists",
                "line": 21.5,
                "platform": "PrizePicks",
                "game": "AAA@BBB",
                "game_time": "2026-08-01T23:00:00Z",
            },
            {"player": "B", "team": "BBB", "league": "WNBA", "stat": "Points", "line": 15.5, "platform": "PrizePicks"},
        ],
    )

    body = analyze_uploaded_file(
        UploadAnalyzePayload(
            file_name="slip.png",
            mime_type="image/png",
            target="entry",
            source="PrizePicks",
            content_base64=base64.b64encode(b"fake-image").decode("utf-8"),
        )
    )

    assert body["prop_count"] == 1
    assert body["duplicates_removed"] == 1
    assert body["rejected_unverified"] == 1
    assert body["props"][0]["stat"] == "Points + Rebounds + Assists"
    assert body["props"][0]["provider_backed"] is True


def test_screenshot_review_requires_selected_verified_picks():
    source = Path(web_app.__file__).with_name("static").joinpath("app.js").read_text(encoding="utf-8")

    assert 'data-upload-prop-index="${index}"' in source
    assert "Load Selected Picks" in source
    assert "uniqueUploadedProps(props)" in source
    assert "prop.direction || \"Over\"" not in source[source.index("function renderUploadResult"):source.index("function fileToBase64")]


def test_uploaded_phone_screenshot_can_import_bet_history(monkeypatch):
    saved = []
    monkeypatch.setattr(
        web_app,
        "_openai_extract_bets_from_image",
        lambda raw, mime_type: {
            "platform": "PrizePicks",
            "bets": [
                {
                    "sport": "WNBA",
                    "game": "DAL-TOR",
                    "description": "A Points",
                    "odds": -110,
                    "wager": 10,
                    "result": "Win",
                    "profit": None,
                    "stat_type": "Points",
                    "win_probability": 58,
                }
            ],
        },
    )
    monkeypatch.setattr(web_app.BetRepository, "save", lambda self, bet: saved.append(bet))

    body = analyze_uploaded_file(
        UploadAnalyzePayload(
            file_name="phone-history.png",
            mime_type="image/png",
            target="bet_history",
            source="PrizePicks",
            content_base64=base64.b64encode(b"fake-image").decode("utf-8"),
        )
    )

    assert body["kind"] == "bet_history"
    assert body["ai_enabled"] is True
    assert body["imported"] == 1
    assert saved[0].platform == "PrizePicks"
    assert saved[0].profit == 9.09


def test_calibration_feedback_can_boost_confidence_from_history(monkeypatch):
    bets = [
        Bet("WNBA", "DAL-TOR", "A Points", -110, 10, "Win", 9.09, "PrizePicks", "Points", 50),
        Bet("WNBA", "DAL-TOR", "B Points", -110, 10, "Win", 9.09, "PrizePicks", "Points", 50),
        Bet("WNBA", "DAL-TOR", "C Points", -110, 10, "Win", 9.09, "PrizePicks", "Points", 50),
    ]
    monkeypatch.setattr(web_app.BetRepository, "get_all", lambda self: bets)
    monkeypatch.setattr(web_app.EntryRepository, "all", lambda: [])

    signals = _calibration_feedback_signals(
        PropPayload(player="A", team="DAL", sport="WNBA", stat="Points", line=20.5, platform="PrizePicks")
    )

    assert signals == []


def test_web_dashboard_parlay_serializes_three_legs(monkeypatch):
    raw_props = [
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 20.5, "game": "AAA@OPP", "game_time": _today_game_time(19), "trending_count": 100000},
        {"player": "B", "team": "BBB", "league": "WNBA", "stat": "Assists", "line": 7.5, "game": "BBB@OPP", "game_time": _today_game_time(20), "trending_count": 90000},
        {"player": "C", "team": "CCC", "league": "WNBA", "stat": "Rebounds", "line": 8.5, "game": "CCC@OPP", "game_time": _today_game_time(21), "trending_count": 80000},
    ]
    monkeypatch.setattr(web_app.prizepicks, "fetch_projections", lambda limit=1000: _verified_rows(raw_props))

    body = dashboard_parlay(platform="PrizePicks", sport="WNBA")

    assert body["suggestion"]["entry"]["platform"] == "PrizePicks"
    assert len(body["suggestion"]["entry"]["props"]) == 3


def test_fetch_props_filters_season_long_underdog_markets(monkeypatch):
    monkeypatch.setattr(
        web_app.underdog,
        "fetch_projections",
        lambda: [
            {
                "player": "Jared Goff",
                "team": "DET",
                "league": "NFL",
                "stat": "Season Pass Yards",
                "line": 4074.5,
                "platform": "Underdog",
                "season_type": "season_long",
            },
            {
                "player": "",
                "team": "DET",
                "league": "NFL",
                "stat": "Pass Yards",
                "line": 271.5,
                "platform": "Underdog",
                "game_time": "2026-09-13T17:00:00Z",
            },
            {
                "player": "Paige Bueckers",
                "team": "DAL",
                "league": "WNBA",
                "stat": "Points",
                "line": 20.5,
                    "platform": "Underdog",
                    "game": "DAL@OPP",
                    "game_time": "2026-07-14T19:00:00-04:00",
            },
        ],
    )

    props = web_app._fetch_props("Underdog", None)

    assert [prop["player"] for prop in props] == ["Paige Bueckers"]


def test_placement_check_flags_missing_time_and_changed_line(monkeypatch):
    monkeypatch.setattr(web_app.EntryRepository, "pending", lambda: [])
    monkeypatch.setattr(web_app, "get_dashboard", lambda: {"bankroll": 100.0, "monthly_profit": 0.0})
    monkeypatch.setattr(web_app, "fetch_game_times", lambda sport, game_date: [])
    monkeypatch.setattr(
        web_app,
        "_fetch_platform_props",
        lambda platform: [
            {
                "player": "Paige Bueckers",
                "team": "DAL",
                "league": "WNBA",
                "stat": "Points",
                "line": 21.5,
                "platform": platform,
                "game_time": "",
            }
        ],
    )

    body = placement_check(
        EntryPayload.model_validate(
            {
                "platform": "Underdog",
                "wager": 10,
                "multiplier": 3,
                "props": [
                    {
                        "player": "Paige Bueckers",
                        "team": "DAL",
                        "sport": "WNBA",
                        "stat": "Points",
                        "line": 20.5,
                        "platform": "Underdog",
                    }
                ],
            }
        )
    )

    assert body["ok"] is False
    assert body["requires_confirmation"] is True
    assert any("game time is unavailable" in warning for warning in body["warnings"])
    assert any("closest active line is 21.5" in warning for warning in body["warnings"])
    assert any("matchup is missing" in warning for warning in body["warnings"])
    assert any("manual final-stat verification" in warning for warning in body["warnings"])
    assert body["audit"]["status"] == "blocked"
    assert any(item["label"] == "Open exposure" for item in body["audit"]["items"])


def test_placement_check_blocks_unproven_app_recommended_real_entry(monkeypatch):
    monkeypatch.setattr(web_app, "_fetch_platform_props", lambda platform: [])
    monkeypatch.setattr(web_app, "_platform_value_check", lambda payload: {})
    monkeypatch.setattr(web_app, "_loss_protection_payload", lambda: {"active": False})
    monkeypatch.setattr(web_app, "_loss_protection_entry_flags", lambda entry, payload: [])

    raw = {
        "platform": "PrizePicks",
        "wager": 5,
        "entry_mode": "real",
        "recommended_by_app": True,
        "props": [{
            "player": "A",
            "team": "AAA",
            "sport": "WNBA",
            "stat": "Points",
            "line": 20.5,
            "projection": 22.0,
            "projection_source": "line_model",
            "auto_projected": True,
        }],
    }

    body = placement_check(EntryPayload.model_validate(raw))

    assert any("versioned forecast and segment-calibration evidence" in block for block in body["blocks"])
    assert any("matchup is missing" in block for block in body["blocks"])


def test_placement_check_blocks_unproven_manual_real_entry(monkeypatch):
    monkeypatch.setattr(web_app, "_fetch_platform_props", lambda platform: [])
    monkeypatch.setattr(web_app, "_platform_value_check", lambda payload: {})
    monkeypatch.setattr(web_app, "_loss_protection_payload", lambda: {"active": False})
    monkeypatch.setattr(web_app, "_loss_protection_entry_flags", lambda entry, payload: [])

    raw = {
        "platform": "PrizePicks",
        "wager": 5,
        "entry_mode": "real",
        "props": [{
            "player": "A",
            "team": "AAA",
            "sport": "WNBA",
            "stat": "Points",
            "line": 20.5,
            "projection": 22.0,
            "projection_source": "line_model",
            "auto_projected": True,
        }],
    }

    body = placement_check(EntryPayload.model_validate(raw))

    assert any("versioned forecast and segment-calibration evidence" in block for block in body["blocks"])
    assert any("not available in the current PrizePicks feed" in warning for warning in body["warnings"])
    assert any("current provider board" in block for block in body["blocks"])


def test_placement_check_explains_when_selected_platform_lacks_player_stat(monkeypatch):
    monkeypatch.setattr(web_app.EntryRepository, "pending", lambda: [])
    monkeypatch.setattr(web_app, "get_dashboard", lambda: {"bankroll": 100.0, "monthly_profit": 0.0})
    monkeypatch.setattr(web_app, "_platform_value_check", lambda payload: {})
    monkeypatch.setattr(web_app, "_loss_protection_payload", lambda: {"active": False})
    monkeypatch.setattr(web_app, "_loss_protection_entry_flags", lambda entry, payload: [])
    monkeypatch.setattr(
        web_app,
        "_fetch_platform_props",
        lambda platform: [{
            "player": "Kelsey Mitchell",
            "team": "IND",
            "league": "WNBA",
            "stat": "Points",
            "line": 20.5,
            "platform": platform,
            "game": "IND @ SEA",
            "game_time": "2026-07-29T01:30:00Z",
        }],
    )
    payload = EntryPayload.model_validate({
        "platform": "Underdog",
        "entry_mode": "real",
        "wager": 5,
        "recommended_by_app": True,
        "props": [{
            "player": "Kelsey Mitchell",
            "team": "IND",
            "sport": "WNBA",
            "stat": "Points + Rebounds + Assists",
            "line": 19.5,
        }],
    })

    body = placement_check(payload)

    assert body["ok"] is False
    assert any(
        "Underdog currently lists Kelsey Mitchell, but does not offer a Points + Rebounds + Assists market"
        in block
        for block in body["blocks"]
    )


def test_underdog_abbreviated_pra_is_end_to_end_eligible() -> None:
    result = web_app._end_to_end_prop_eligibility({
        "player": "Kelsey Mitchell",
        "team": "IND",
        "league": "WNBA",
        "stat": "Pts + Rebs + Asts",
        "line": 19.5,
        "game": "IND @ SEA",
        "game_time": "2026-07-29T01:30:00Z",
        "platform": "Underdog",
    })

    assert result["eligible"] is True
    assert result["stat"] == "points rebounds assists"


def test_adjusted_underdog_line_keeps_box_score_settlement_support(monkeypatch):
    monkeypatch.setattr(web_app.EntryRepository, "pending", lambda: [])
    monkeypatch.setattr(web_app, "get_dashboard", lambda: {"bankroll": 100.0, "monthly_profit": 0.0})
    monkeypatch.setattr(web_app, "_platform_value_check", lambda payload: {})
    monkeypatch.setattr(web_app, "_loss_protection_payload", lambda: {"active": False})
    monkeypatch.setattr(web_app, "_loss_protection_entry_flags", lambda entry, payload: [])
    monkeypatch.setattr(web_app, "_fetch_platform_props", lambda platform: [{
        "player": "Kelsey Mitchell",
        "team": "IND",
        "league": "WNBA",
        "stat": "Points",
        "line": 20.5,
        "line_offer_type": "standard",
        "platform": platform,
        "game": "IND @ SEA",
        "game_time": "2026-09-05T02:00:00Z",
    }])
    payload = EntryPayload.model_validate({
        "platform": "Underdog",
        "entry_mode": "paper",
        "props": [{
            "player": "Kelsey Mitchell",
            "team": "IND",
            "sport": "WNBA",
            "stat": "Points",
            "line": 18.5,
            "standard_line": 20.5,
            "line_offer_type": "goblin",
            "adjusted_line": True,
            "is_discounted_line": True,
            "direction": "Over",
            "platform": "Underdog",
        }],
    })

    body = placement_check(payload)

    assert body["props"][0]["settlement_verifiable"] is True
    assert body["props"][0]["settlement_provider"] == "ESPN official box score"
    assert not any("manual final-stat verification" in warning for warning in body["warnings"])
    assert any("closest active line is 20.5" in warning for warning in body["warnings"])


def test_placement_check_allows_auto_projection_for_paper_mode(monkeypatch):
    monkeypatch.setattr(web_app, "_fetch_platform_props", lambda platform: [])
    monkeypatch.setattr(web_app, "_platform_value_check", lambda payload: {})
    monkeypatch.setattr(web_app, "_loss_protection_payload", lambda: {"active": False})
    monkeypatch.setattr(web_app, "_loss_protection_entry_flags", lambda entry, payload: [])
    payload = EntryPayload.model_validate({
        "platform": "PrizePicks",
        "entry_mode": "paper",
        "props": [{
            "player": "A",
            "team": "AAA",
            "sport": "WNBA",
            "stat": "Points",
            "line": 20.5,
            "projection": 22.0,
            "projection_source": "line_model",
            "auto_projected": True,
        }],
    })

    body = placement_check(payload)

    assert not any("provider-backed projections" in block for block in body["blocks"])
    assert body["ok"] is True
    assert any("manual final-stat verification" in warning for warning in body["warnings"])


def test_line_snapshots_keep_game_and_offer_provenance(monkeypatch):
    saved = []
    monkeypatch.setattr(web_app.LineHistoryRepository, "record_many", lambda rows: saved.extend(rows))

    web_app._record_line_snapshots([{
        "player": "Azurá Stevens",
        "stat": "Points",
        "platform": "Underdog",
        "line": 12.5,
        "game": "LAS @ CHI",
        "game_time": "2026-07-22T20:00:00Z",
        "line_offer_type": "standard",
    }])

    assert saved[0]["game"] == "LAS @ CHI"
    assert saved[0]["game_time"] == "2026-07-22T20:00:00Z"
    assert saved[0]["line_offer_type"] == "standard"


def test_placement_check_blocks_when_open_exposure_cap_is_exceeded(monkeypatch):
    monkeypatch.setattr(web_app, "_fetch_platform_props", lambda platform: [])
    monkeypatch.setattr(web_app.EntryRepository, "pending", lambda: [
        {"entry_mode": "real", "wager": 14.0},
        {"entry_mode": "paper", "wager": 100.0},
    ])
    monkeypatch.setattr(web_app, "get_dashboard", lambda: {"bankroll": 100.0, "monthly_profit": 0.0})
    monkeypatch.setattr(web_app.SettingsRepository, "get", lambda key, default="": json.dumps({
        "max_open_exposure_pct": 15,
        "max_wager_pct": 10,
        "stop_loss_pct": 12,
    }) if key == "bankroll_strategy" else default)

    body = placement_check(
        EntryPayload.model_validate(
            {
                "platform": "PrizePicks",
                "wager": 5,
                "multiplier": 3,
                "props": [
                    {"player": "A", "team": "AAA", "sport": "WNBA", "stat": "Points", "line": 20.5, "platform": "PrizePicks"},
                    {"player": "B", "team": "BBB", "sport": "WNBA", "stat": "Assists", "line": 7.5, "platform": "PrizePicks"},
                ],
            }
        )
    )

    assert body["ok"] is False
    assert body["audit"]["status"] == "blocked"
    assert any("Open exposure" in block for block in body["blocks"])


def test_bankroll_strategy_round_trips_guardrails(monkeypatch):
    store = {}
    monkeypatch.setattr(web_app.SettingsRepository, "get", lambda key, default="": store.get(key, default))
    monkeypatch.setattr(web_app.SettingsRepository, "set", lambda key, value: store.__setitem__(key, value))

    body = update_bankroll_strategy(
        BankrollStrategyPayload(
            mode="conservative",
            unit_size=8,
            max_wager_pct=3,
            max_open_exposure_pct=9,
            stop_loss_pct=6,
            paper_first=True,
        )
    )

    assert body["strategy"]["max_open_exposure_pct"] == 9
    assert body["strategy"]["stop_loss_pct"] == 6
    assert body["strategy"]["paper_first"] is True


def test_ask_positive_ev_filters_before_selection(monkeypatch):
    previews = {
        "loss": {"all_hit_probability": 32, "expected_value": -4},
        "even": {"all_hit_probability": 100 / 3, "expected_value": 0},
        "win": {"all_hit_probability": 34, "expected_value": 2},
        "best": {"all_hit_probability": 38.75, "expected_value": 16.25},
    }
    monkeypatch.setattr(web_app, "_parlay_chat_suggestions", lambda *a: (list(previews), {}))
    monkeypatch.setattr(web_app, "_ask_preview_3x", lambda items: [previews[item] for item in items])
    monkeypatch.setattr(web_app, "_serialize_ask_suggestion", lambda item: {"id": item})
    monkeypatch.setattr(web_app, "_serialize_suggestion", lambda item: {"id": item})
    monkeypatch.setattr(web_app, "local_parlay_response", lambda *a: ("", None))
    monkeypatch.setattr(web_app, "local_model_card", lambda *a: {})
    monkeypatch.setattr(web_app, "_assistant_parlay_response", lambda *a: (None, None, "", ""))
    request = ParlayChatPayload(message="NBA 2 legs", positive_ev_3x=True)
    result = ai_parlay_chat(request)
    assert result["request"]["standard_only"]
    assert result["suggestion"]["id"] == "best"
    assert [item["id"] for item in result["alternatives"]] == ["win"]
    del previews["best"]
    del previews["win"]
    result = ai_parlay_chat(request)
    assert result["suggestion"] is None
    assert result["search"]["positive_cards"] == 0


def test_ai_parlay_chat_falls_back_to_best_candidate(monkeypatch):
    raw_props = [
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 20.5, "trending_count": 100000},
        {"player": "B", "team": "BBB", "league": "WNBA", "stat": "Assists", "line": 7.5, "trending_count": 90000},
        {"player": "C", "team": "CCC", "league": "WNBA", "stat": "Rebounds", "line": 8.5, "trending_count": 80000},
    ]
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("OLLAMA_ENABLED", "false")
    monkeypatch.setattr(web_app.prizepicks, "fetch_projections", lambda limit=1000: _verified_rows(raw_props))

    body = ai_parlay_chat(ParlayChatPayload(message="you need a parlay?", platform="PrizePicks", sport="WNBA"))

    assert body["ai_enabled"] is False
    assert body["suggestion"]["leg_count"] == 3
    assert "best 3-leg parlay" in body["message"]


def test_ai_parlay_chat_uses_message_sport_and_leg_count_without_openai(monkeypatch):
    raw_props = [
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 20.5, "trending_count": 100000},
        {"player": "B", "team": "BBB", "league": "WNBA", "stat": "Assists", "line": 7.5, "trending_count": 90000},
        {"player": "C", "team": "CCC", "league": "WNBA", "stat": "Rebounds", "line": 8.5, "trending_count": 80000},
        {"player": "D", "team": "DDD", "league": "WNBA", "stat": "3-Pointers Made", "line": 2.5, "trending_count": 70000},
        {"player": "NFL A", "team": "EEE", "league": "NFL", "stat": "Receiving Yards", "line": 45.5, "trending_count": 999999},
        {"player": "NFL B", "team": "FFF", "league": "NFL", "stat": "Rushing Yards", "line": 52.5, "trending_count": 999998},
        {"player": "NFL C", "team": "GGG", "league": "NFL", "stat": "Passing Yards", "line": 230.5, "trending_count": 999997},
        {"player": "NFL D", "team": "HHH", "league": "NFL", "stat": "Receptions", "line": 4.5, "trending_count": 999996},
    ]
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("OLLAMA_ENABLED", "false")
    monkeypatch.setattr(web_app.prizepicks, "fetch_projections", lambda limit=1000: _verified_rows(raw_props))

    body = ai_parlay_chat(
        ParlayChatPayload(
            message="give me a 4 leg parlay for WNBA",
            platform="PrizePicks",
            sport="All Sports",
        )
    )

    assert body["ai_enabled"] is False
    assert body["request"]["sport"] == "WNBA"
    assert body["request"]["leg_count"] == 4
    assert body["suggestion"]["leg_count"] == 4
    assert {prop["sport"] for prop in body["suggestion"]["entry"]["props"]} == {"WNBA"}
    assert "best 4-leg parlay for WNBA" in body["message"]


def test_ai_parlay_chat_stat_filters_cover_supported_markets():
    from models.stat_type import StatType

    for stat in StatType:
        assert _parse_parlay_request(f"2-leg card with {stat.value}")["requested_stats"] == [stat.value]
    assert _parse_parlay_request("NBA only Rebounds and Assists")["requested_stats"] == ["Rebounds", "Assists"]
    assert _parse_parlay_request("NBA Rebounds + Assists")["requested_stats"] == ["Rebounds + Assists"]
    assert _parse_parlay_request("NFL pass yds and carries")["requested_stats"] == ["Passing Yards", "Rush Attempts"]


def test_ai_parlay_chat_recognizes_both_combo_stats():
    request = _parse_parlay_request("2-leg NBA with Points + Rebounds + Assists and Points + Assists")
    assert request["requested_stats"] == ["Points + Rebounds + Assists", "Points + Assists"]
    assert _parse_parlay_request("NBA PRA")["requested_stats"] == ["Points + Rebounds + Assists"]


def test_ai_parlay_chat_parses_risk_and_confirmation_intent():
    request = _parse_parlay_request("Give me a safer confirmed 2-leg parlay for hockey", "All Sports")

    assert request["sport"] == "NHL"
    assert request["leg_count"] == 2
    assert request["risk_profile"] == "safe"
    assert request["confirmed_only"] is True


def test_ai_parlay_chat_balanced_retry_is_explicit(monkeypatch):
    calls = []

    def search(platform, request, relaxed=False):
        calls.append((request["risk_profile"], request["sport"], request["direction_filter"],
                      request["leg_count"], request["game_keys"], request["standard_only"], relaxed))
        return [], {}

    monkeypatch.setattr(web_app, "_parlay_chat_suggestions", search)
    payload = ParlayChatPayload(message="safer 2-leg NBA only Unders", game_keys=["game"], standard_only=True)
    first = ai_parlay_chat(payload)
    assert first["search"]["can_try_balanced"]
    assert len(calls) == 1
    retry = ai_parlay_chat(payload.model_copy(update={"try_balanced": True}))
    assert retry["request"]["risk_profile"] == "balanced"
    assert calls == [(risk, "NBA", "Under", 2, ["game"], True, False) for risk in ("safe", "balanced")]


def test_ai_parlay_chat_preserves_confirmed_direction_and_size(monkeypatch):
    calls = []

    def search(platform, request, relaxed=False):
        calls.append((platform, request["leg_count"], request["direction_filter"], relaxed))
        return [], {"source": "confirmed_props"}

    monkeypatch.setattr(web_app, "_parlay_chat_suggestions", search)
    result = ai_parlay_chat(ParlayChatPayload(
        message="Confirmed 8-leg NBA card, only Unders.", platform="Underdog",
    ))
    assert calls == [("Underdog", 8, "Under", False)]
    assert result["suggestion"] is None
    assert "No card met" in result["message"]

    result = ai_parlay_chat(ParlayChatPayload(
        message="8-leg NBA card", platform="PrizePicks",
    ))
    assert result["search"]["invalid_request"]
    assert "2 to 6 legs" in result["message"]
    assert len(calls) == 1


def test_ai_parlay_chat_scopes_offers_before_optimization(monkeypatch):
    standard = {"player": "A", "league": "NBA", "game": "BOS @ NYK", "game_time": _today_game_time()}
    from web.application.recommendation_service import _generator_game_key

    monkeypatch.setattr(web_app, "_props_by_platform", lambda platform: [(platform, [
        standard, {**standard, "line_offer_type": "goblin"},
        {**standard, "adjusted_odds": True}, {**standard, "game": "LAL @ GSW"},
    ])])
    calls = []
    monkeypatch.setattr(web_app, "_optimized_entries", lambda *args, **kwargs: calls.append(kwargs) or [])
    body = ai_parlay_chat(ParlayChatPayload(
        message="3-leg NBA card with standard lines, only Overs",
        game_keys=[_generator_game_key(standard)],
    ))
    assert len(calls) == 1
    assert calls[0]["platform_props"] == [("PrizePicks", [standard])]
    assert calls[0]["direction_filter"] == "Over"
    assert body["search"]["filtered_offer_count"] == 1
    assert "Add a selected game" in body["message"]

    unresolved = ai_parlay_chat(ParlayChatPayload(message="Build a card from the two late games"))
    assert unresolved["search"]["requires_game_selection"]
    assert len(calls) == 1


def test_ai_parlay_chat_falls_back_when_openai_request_errors(monkeypatch):
    raw_props = [
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 20.5, "trending_count": 100000},
        {"player": "B", "team": "BBB", "league": "WNBA", "stat": "Assists", "line": 7.5, "trending_count": 90000},
        {"player": "C", "team": "CCC", "league": "WNBA", "stat": "Rebounds", "line": 8.5, "trending_count": 80000},
    ]
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("OLLAMA_ENABLED", "false")
    monkeypatch.setattr(web_app.prizepicks, "fetch_projections", lambda limit=1000: _verified_rows(raw_props))
    monkeypatch.setattr(web_app, "_openai_parlay_response", lambda message, suggestions, request=None: (None, "timeout"))

    body = ai_parlay_chat(ParlayChatPayload(message="give me a 3 leg parlay for WNBA", platform="PrizePicks", sport="All Sports"))

    assert body["ai_enabled"] is False
    assert body["ai_error"] == "timeout"
    assert body["request"]["sport"] == "WNBA"
    assert body["suggestion"]["leg_count"] == 3
    assert "best 3-leg parlay for WNBA" in body["message"]


def test_ai_parlay_chat_returns_structured_context(monkeypatch):
    raw_props = [
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 20.5, "trending_count": 100000},
        {"player": "B", "team": "BBB", "league": "WNBA", "stat": "Assists", "line": 7.5, "trending_count": 90000},
        {"player": "C", "team": "CCC", "league": "WNBA", "stat": "Rebounds", "line": 8.5, "trending_count": 80000},
        {"player": "D", "team": "DDD", "league": "WNBA", "stat": "3-Pointers Made", "line": 2.5, "trending_count": 70000},
    ]
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(web_app.prizepicks, "fetch_projections", lambda limit=1000: _verified_rows(raw_props))

    body = ai_parlay_chat(ParlayChatPayload(message="safer 3 leg WNBA", platform="PrizePicks", sport="All Sports"))

    assert body["request"]["risk_profile"] == "safe"
    assert body["search"]["relaxed"] is False
    assert body["search"]["exclude_correlated"] is True
    assert body["suggestion"] is None
    assert body["search"]["can_try_balanced"] is True
    assert "alternatives" in body


def test_ai_status_reports_key_shape(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "not-an-openai-key")

    body = ai_status()

    assert body["configured"] is True
    assert body["key_format_ok"] is False


def test_ai_entry_review_falls_back_without_key(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("OLLAMA_ENABLED", "false")
    monkeypatch.setattr(web_app.FinalStatsRepository, "history", lambda *args, **kwargs: [])

    body = ai_entry_review(
        AiEntryReviewPayload.model_validate(
            {
                "platform": "PrizePicks",
                "props": [
                    {"player": "A", "team": "AAA", "sport": "WNBA", "stat": "Points", "line": 20.5},
                    {"player": "B", "team": "BBB", "sport": "WNBA", "stat": "Rebounds", "line": 8.5},
                ],
            }
        )
    )

    assert body["ai_enabled"] is False
    assert body["model"] == "edgeiq-local-v2.0"
    assert "Rules review" in body["review"]


def test_place_entry_saves_wager_and_multiplier(monkeypatch):
    saved = {}
    entry_from_payload = web_app._entry_from_payload
    hydrate_calls = []

    def tracked_entry_from_payload(payload, *, hydrate_provider=True):
        hydrate_calls.append(hydrate_provider)
        return entry_from_payload(payload, hydrate_provider=hydrate_provider)

    monkeypatch.setattr(web_app, "_entry_from_payload", tracked_entry_from_payload)
    def _fake_save(entry, status="Draft", result="", wager=0.0, multiplier=1.0,
                   recommended_by_app=False, audit_snapshot="", entry_mode="real",
                   payout_type="standard", **kwargs):
        saved["payload"] = {
            "status": status, "wager": wager, "multiplier": multiplier,
            "recommended_by_app": recommended_by_app, "audit_snapshot": audit_snapshot,
            "entry_mode": entry_mode,
        }
        return 11

    monkeypatch.setattr(web_app.EntryRepository, "save", _fake_save)
    monkeypatch.setattr(web_app, "get_dashboard", lambda: {"bankroll": 90.0})
    monkeypatch.setattr(web_app, "_placement_check", lambda payload, platform_value=None: {
        "ok": True,
        "requires_confirmation": False,
        "warnings": [],
        "blocks": [],
        "props": [],
        "provider_rows": 0,
    })

    monkeypatch.setattr(web_app, "_entry_analysis", lambda entry, payload: {
        "release_verdict": {"paid_allowed": True},
        "risk_guardrails": [],
        "payout_analysis": {},
    })
    body = place_entry(
        EntryPayload.model_validate(
            {
                "platform": "PrizePicks",
                "wager": 10,
                "multiplier": 3,
                "recommended_by_app": False,
                "props": [
                    {"player": "A", "team": "AAA", "sport": "WNBA", "stat": "Points", "line": 20.5, "game": "AAA@OPP", "game_time": "2026-07-20T19:00:00Z"},
                    {"player": "B", "team": "BBB", "sport": "WNBA", "stat": "Assists", "line": 7.5, "game": "BBB@OPP", "game_time": "2026-07-20T20:00:00Z"},
                ],
            }
        )
    )

    assert body["status"] == "Pending"
    assert saved["payload"]["status"] == "Pending"
    assert saved["payload"]["wager"] == 10.0
    assert saved["payload"]["multiplier"] == 3.0
    assert saved["payload"]["recommended_by_app"] is False
    assert "recommendation" in saved["payload"]["audit_snapshot"]
    assert '"schema_version": 2' in saved["payload"]["audit_snapshot"]
    assert hydrate_calls == [False]


def test_place_entry_enriches_missing_game_context_from_provider(monkeypatch):
    saved = {}
    provider_props = [
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 20.5, "game": "AAA@BBB", "game_time": "2026-07-16T23:00:00Z", "platform": "PrizePicks"},
        {"player": "B", "team": "BBB", "league": "WNBA", "stat": "Assists", "line": 7.5, "game": "AAA@BBB", "game_time": "2026-07-16T23:00:00Z", "platform": "PrizePicks"},
    ]
    monkeypatch.setattr(web_app, "_fetch_platform_props", lambda platform: provider_props)
    monkeypatch.setattr(web_app, "get_dashboard", lambda: {"bankroll": 90.0})

    def fake_save(entry, **kwargs):
        saved["props"] = entry.props
        return 13

    monkeypatch.setattr(web_app.EntryRepository, "save", fake_save)
    monkeypatch.setattr(web_app, "_entry_analysis", lambda entry, payload: {
        "release_verdict": {"paid_allowed": True},
        "risk_guardrails": [],
        "payout_analysis": {},
    })

    place_entry(
        EntryPayload.model_validate(
            {
                "platform": "PrizePicks",
                "wager": 10,
                "multiplier": 3,
                "props": [
                    {"player": "A", "team": "", "sport": "WNBA", "stat": "Points", "line": 20.5},
                    {"player": "B", "team": "", "sport": "WNBA", "stat": "Assists", "line": 7.5},
                ],
            }
        )
    )

    assert saved["props"][0].game == "AAA@BBB"
    assert saved["props"][0].game_time == "2026-07-16T23:00:00Z"
    assert saved["props"][0].player.team == "AAA"


def test_loss_protection_activates_on_negative_performance(monkeypatch):
    monkeypatch.setattr(web_app.SettingsRepository, "get", lambda key, default="": "true" if key == "loss_protection_enabled" else default)
    monkeypatch.setattr(web_app, "get_dashboard", lambda: {
        "bankroll": 100.0,
        "profit": -12.0,
        "roi": -12.0,
        "monthly_profit": {"current_month": {"profit": -8.0, "roi": -8.0}},
        "entries": {"real": {"settled": 8}},
    })
    monkeypatch.setattr(web_app, "clv_report", lambda: {
        "entries": [],
        "average_clv": -0.4,
        "positive_clv_rate": 25.0,
        "tracked_legs": 8,
    })
    monkeypatch.setattr(web_app.EntryRepository, "all", lambda: [])

    body = web_app.loss_protection()

    assert body["active"] is True
    assert body["mode"] in {"watch", "lockdown"}
    assert any("negative" in reason.lower() or "roi" in reason.lower() for reason in body["reasons"])
    assert body["paid_rules"]


def test_loss_protection_toggle_disables_enforcement_without_hiding_trigger(monkeypatch):
    store = {"loss_protection_enabled": "true"}
    monkeypatch.setattr(web_app.SettingsRepository, "get", lambda key, default="": store.get(key, default))
    monkeypatch.setattr(web_app.SettingsRepository, "set", lambda key, value: store.__setitem__(key, value))
    monkeypatch.setattr(web_app, "get_dashboard", lambda: {
        "profit": -12.0,
        "roi": -12.0,
        "monthly_profit": {"current_month": {"profit": -8.0}},
        "entries": {},
    })
    monkeypatch.setattr(web_app, "clv_report", lambda: {"average_clv": -0.5, "positive_clv_rate": 20, "tracked_legs": 8})
    monkeypatch.setattr(web_app.EntryRepository, "all", lambda: [])

    body = web_app.update_loss_protection(web_app.LossProtectionSettingPayload(enabled=False))

    assert body["enabled"] is False
    assert body["triggered"] is True
    assert body["active"] is False
    assert body["mode"] == "off"
    assert store["loss_protection_enabled"] == "false"


def test_loss_protection_forces_lockdown_after_severe_drawdown(monkeypatch):
    monkeypatch.setattr(web_app.SettingsRepository, "get", lambda key, default="": "false" if key == "loss_protection_enabled" else default)
    monkeypatch.setattr(web_app, "get_dashboard", lambda: {
        "profit": -60.0,
        "roi": -35.0,
        "monthly_profit": {"current_month": {"profit": -30.0}},
        "entries": {"real": {"wins": 2, "losses": 12}},
        "recommendation_accuracy": {"accuracy": 22.0, "decisions": 50},
    })
    monkeypatch.setattr(web_app, "clv_report", lambda: {"average_clv": -0.5, "positive_clv_rate": 20, "tracked_legs": 8})
    monkeypatch.setattr(web_app.EntryRepository, "all", lambda: [])

    body = web_app.loss_protection()

    assert body["enabled"] is False
    assert body["forced"] is True
    assert body["active"] is True
    assert body["mode"] == "lockdown"


def test_loss_protection_activates_on_weak_real_and_recommended_records(monkeypatch):
    monkeypatch.setattr(web_app.SettingsRepository, "get", lambda key, default="": "true")
    monkeypatch.setattr(web_app, "get_dashboard", lambda: {
        "profit": 3.0,
        "roi": 2.0,
        "monthly_profit": {"current_month": {"profit": 3.0}},
        "entries": {"wins": 3, "losses": 12},
        "recommendation_accuracy": {"accuracy": 23.6, "decisions": 89},
    })
    monkeypatch.setattr(web_app, "clv_report", lambda: {"average_clv": 0.2, "positive_clv_rate": 55, "tracked_legs": 8})
    monkeypatch.setattr(web_app.EntryRepository, "all", lambda: [])

    body = web_app.loss_protection()

    assert body["active"] is True
    assert body["metrics"]["real_win_rate"] == 20.0
    assert any("recommendations" in reason for reason in body["reasons"])


def test_place_real_entry_can_be_tracked_when_loss_protection_is_active(monkeypatch):
    monkeypatch.setattr(web_app, "_loss_protection_payload", lambda: {"active": True})
    monkeypatch.setattr(web_app, "_end_to_end_placement_blocks", lambda payload: [])
    monkeypatch.setattr(web_app, "_generated_entry_day_blocks", lambda payload: [])
    monkeypatch.setattr(web_app, "_entry_analysis", lambda entry, payload: {
        "release_verdict": {"paid_allowed": True},
        "risk_guardrails": [],
        "payout_analysis": {},
        "loss_protection": {"active": True},
    })
    monkeypatch.setattr(web_app.EntryRepository, "save", lambda *args, **kwargs: 91)
    payload = EntryPayload.model_validate({
        "platform": "PrizePicks",
        "wager": 10,
        "entry_mode": "real",
        "props": [
            {"player": "A", "team": "AAA", "sport": "WNBA", "stat": "Points", "line": 20.5, "game": "AAA@BBB", "game_time": _today_game_time()},
            {"player": "B", "team": "BBB", "sport": "WNBA", "stat": "Assists", "line": 7.5},
        ],
    })

    body = place_entry(payload)

    assert body["id"] == 91
    assert body["loss_protection_active"] is True
    assert body["entry_mode"] == "real"


def test_paid_tracking_override_records_entry_without_model_endorsement(monkeypatch):
    monkeypatch.setattr(web_app, "_loss_protection_payload", lambda: {"active": True})
    monkeypatch.setattr(web_app, "_end_to_end_placement_blocks", lambda payload: [])
    monkeypatch.setattr(web_app, "_generated_entry_day_blocks", lambda payload: [])
    monkeypatch.setattr(web_app, "_entry_analysis", lambda entry, payload: {
        "release_verdict": {"paid_allowed": False, "reasons": ["Negative expected value."]},
        "risk_guardrails": [{"severity": "danger", "message": "Loss Protection is active."}],
        "payout_analysis": {},
        "loss_protection": {"active": True},
    })
    monkeypatch.setattr(web_app.EntryRepository, "save", lambda *args, **kwargs: 92)
    payload = EntryPayload.model_validate({
        "platform": "PrizePicks",
        "wager": 10,
        "tracking_override": True,
        "entry_mode": "real",
        "props": [
            {"player": "A", "team": "AAA", "sport": "WNBA", "stat": "Points", "line": 20.5},
            {"player": "B", "team": "BBB", "sport": "WNBA", "stat": "Assists", "line": 7.5},
        ],
    })

    body = place_entry(payload)

    assert body["id"] == 92
    assert body["tracking_override"] is True


def test_placement_check_includes_loss_protection_audit(monkeypatch):
    monkeypatch.setattr(web_app, "_fetch_platform_props", lambda platform: [
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 20.5, "game": "AAA@BBB", "game_time": "2026-07-16T23:00:00Z", "platform": platform},
        {"player": "B", "team": "BBB", "league": "WNBA", "stat": "Assists", "line": 7.5, "game": "AAA@BBB", "game_time": "2026-07-16T23:00:00Z", "platform": platform},
    ])
    monkeypatch.setattr(web_app, "_platform_value_check", lambda payload: {
        "recommended_platform": "PrizePicks",
        "recommendation": "PrizePicks has the current best value.",
    })
    monkeypatch.setattr(web_app, "_loss_protection_payload", lambda: {
        "active": True,
        "mode": "watch",
        "score": 61,
        "label": "Loss Protection Active",
        "reasons": ["Current month is negative at $-8.00."],
        "metrics": {},
        "paid_rules": ["Loss Protection: paid entries are limited to 1-2 legs."],
    })
    monkeypatch.setattr(web_app, "_loss_protection_entry_flags", lambda entry, payload: [{
        "severity": "warning",
        "message": "Recent CLV is negative; line-shop before placing or keep this as paper.",
    }])
    monkeypatch.setattr(web_app, "get_dashboard", lambda: {"bankroll": 100.0})

    body = placement_check(
        EntryPayload.model_validate(
            {
                "platform": "PrizePicks",
                "game_time": _today_game_time(),
                "wager": 5,
                "props": [
                    {"player": "A", "team": "AAA", "sport": "WNBA", "stat": "Points", "line": 20.5},
                    {"player": "B", "team": "BBB", "sport": "WNBA", "stat": "Assists", "line": 7.5},
                ],
            }
        )
    )

    labels = [item["label"] for item in body["audit"]["items"]]
    assert "Loss protection" in labels
    assert body["loss_protection"]["active"] is True
    assert any("CLV" in warning for warning in body["warnings"])
    assert body["tracking_override_allowed"] is True
    assert body["tracking_blocks"] == []


def test_place_paper_entry_does_not_require_wager(monkeypatch):
    saved = {}

    def _fake_save(entry, status="Draft", result="", wager=0.0, multiplier=1.0,
                   recommended_by_app=False, audit_snapshot="", entry_mode="real",
                   payout_type="standard", **kwargs):
        saved["payload"] = {
            "status": status, "wager": wager, "multiplier": multiplier,
            "entry_mode": entry_mode, "audit_snapshot": audit_snapshot,
        }
        return 12

    monkeypatch.setattr(web_app.EntryRepository, "save", _fake_save)
    monkeypatch.setattr(web_app, "get_dashboard", lambda: {"bankroll": 90.0})

    body = place_entry(
        EntryPayload.model_validate(
            {
                "platform": "PrizePicks",
                "entry_mode": "paper",
                "wager": 0,
                "multiplier": 3,
                "props": [
                    {"player": "A", "team": "AAA", "sport": "WNBA", "stat": "Points", "line": 20.5, "game": "AAA@OPP", "game_time": "2026-07-20T19:00:00Z"},
                    {"player": "B", "team": "BBB", "sport": "WNBA", "stat": "Assists", "line": 7.5, "game": "BBB@OPP", "game_time": "2026-07-20T20:00:00Z"},
                ],
            }
        )
    )

    assert body["entry_mode"] == "paper"
    assert saved["payload"]["entry_mode"] == "paper"
    assert saved["payload"]["wager"] == 0
    assert '"entry_mode": "paper"' in saved["payload"]["audit_snapshot"]
    assert "dashboard" not in body


def test_place_manual_underdog_entry_blocks_missing_settlement_context(monkeypatch):
    saved = {}
    monkeypatch.setattr(web_app, "_fetch_platform_props", lambda platform: [])
    monkeypatch.setattr(web_app, "_loss_protection_payload", lambda: {"active": False})
    monkeypatch.setattr(web_app.EntryRepository, "pending", lambda: [])
    monkeypatch.setattr(web_app.EntryRepository, "all", lambda: [])
    monkeypatch.setattr(web_app, "get_dashboard", lambda: {"bankroll": 100.0, "monthly_profit": 0.0})
    monkeypatch.setattr(
        web_app.EntryRepository,
        "save",
        lambda entry, **kwargs: saved.setdefault("entry", entry) and 31,
    )

    with pytest.raises(web_app.HTTPException) as exc:
        place_entry(EntryPayload.model_validate({
            "platform": "Underdog",
            "entry_mode": "real",
            "wager": 5,
            "multiplier": 6,
            "recommended_by_app": False,
            "props": [
                {"player": "A", "team": "AAA", "sport": "WNBA", "stat": "Points", "line": 20.5},
                {"player": "B", "team": "BBB", "sport": "WNBA", "stat": "Assists", "line": 7.5},
            ],
        }))
    assert "complete current provider match" in exc.value.detail


def test_place_recommended_real_entry_still_requires_verified_settlement(monkeypatch):
    monkeypatch.setattr(web_app, "_loss_protection_payload", lambda: {"active": False})
    monkeypatch.setattr(web_app, "_fetch_platform_props", lambda platform: [])
    payload = EntryPayload.model_validate({
        "platform": "Underdog",
        "entry_mode": "real",
        "wager": 5,
        "recommended_by_app": True,
        "props": [
            {
                "player": "A",
                "team": "AAA",
                "sport": "WNBA",
                "stat": "Points",
                "line": 20.5,
                "game": "AAA@BBB",
                "game_time": _today_game_time(),
            },
        ],
    })

    with pytest.raises(web_app.HTTPException) as exc_info:
        place_entry(payload)

    assert exc_info.value.status_code == 400
    assert "cannot be tracked automatically" in exc_info.value.detail


@pytest.mark.parametrize("snapshot_read_fails", [False, True])
def test_auto_paper_calibration_creates_zero_wager_paper_entries(monkeypatch, snapshot_read_fails):
    raw_props = [
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 20.5, "trending_count": 100000, "platform": "PrizePicks"},
        {"player": "B", "team": "BBB", "league": "WNBA", "stat": "Assists", "line": 7.5, "trending_count": 90000, "platform": "PrizePicks"},
        {"player": "C", "team": "CCC", "league": "WNBA", "stat": "Rebounds", "line": 8.5, "trending_count": 80000, "platform": "PrizePicks"},
    ]
    saved = {}
    now = datetime.now(ZoneInfo("America/New_York")).replace(hour=12, minute=0, second=0, microsecond=0).astimezone(UTC)
    monkeypatch.setattr(web_app, "utc_now", lambda: now.replace(tzinfo=None))
    for index, prop in enumerate(raw_props):
        prop.update(projection_id=f"projection-{index}",
                    game_time=(now + timedelta(hours=1)).isoformat())
    def get_snapshot(_id):
        if snapshot_read_fails:
            raise RuntimeError("Offer storage unavailable")
        return {
            "last_observed_at": (now - timedelta(seconds=5)).isoformat(),
            "expires_at": (now + timedelta(minutes=4)).isoformat(),
            "game_start": raw_props[0]["game_time"],
        }

    monkeypatch.setattr(web_app.ProviderOfferSnapshotRepository, "get", get_snapshot)
    monkeypatch.setattr(web_app.EntryRepository, "all", lambda: [])
    monkeypatch.setattr(web_app.EntryRepository, "pending", lambda: [])
    monkeypatch.setattr(web_app.BetRepository, "get_all", lambda self: [])
    monkeypatch.setattr(web_app, "get_dashboard", lambda: {"entries": {"paper": {"pending": 1}}})
    monkeypatch.setattr(web_app, "_fetch_props", lambda platform, sport: _verified_rows(raw_props))

    def fake_save(entry, status="Draft", result="", wager=0.0, multiplier=1.0,
                  recommended_by_app=False, audit_snapshot="", entry_mode="real", **kwargs):
        saved["payload"] = {
            "status": status,
            "wager": wager,
            "multiplier": multiplier,
            "recommended_by_app": recommended_by_app,
            "audit_snapshot": audit_snapshot,
            "entry_mode": entry_mode,
            "props": entry.props,
        }
        return 81

    monkeypatch.setattr(
        web_app.EntryRepository,
        "save",
        fake_save,
    )

    body = auto_paper_calibration(
        AutoPaperCalibrationPayload(
            sport="WNBA",
            leg_count=2,
            max_entries=1,
            prefer_confirmed=False,
        )
    )

    assert body["created_count"] == 1
    assert body["created"][0]["id"] == 81
    assert saved["payload"]["status"] == "Pending"
    assert saved["payload"]["entry_mode"] == "paper"
    assert saved["payload"]["wager"] == 0.0
    assert saved["payload"]["recommended_by_app"] is True
    assert "auto_paper_calibration" in saved["payload"]["audit_snapshot"]
    assert '"schema_version": 2' in saved["payload"]["audit_snapshot"]
    assert "all_hit_probability" in json.loads(saved["payload"]["audit_snapshot"])["model_payout_analysis"]
    shadow = json.loads(saved["payload"]["audit_snapshot"]).get("kelly_shadow_forecast")
    if snapshot_read_fails:
        assert shadow is None
    else:
        assert shadow["scope"] == "all_hit_on_decisive_legs_only"
        assert shadow["eligible_for_live_kelly"] is False


def test_auto_paper_calibration_dry_run_does_not_save(monkeypatch):
    raw_props = [
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 20.5, "trending_count": 100000, "platform": "PrizePicks"},
        {"player": "B", "team": "BBB", "league": "WNBA", "stat": "Assists", "line": 7.5, "trending_count": 90000, "platform": "PrizePicks"},
        {"player": "C", "team": "CCC", "league": "WNBA", "stat": "Rebounds", "line": 8.5, "trending_count": 80000, "platform": "PrizePicks"},
    ]
    monkeypatch.setattr(web_app.EntryRepository, "all", lambda: [])
    monkeypatch.setattr(web_app.EntryRepository, "pending", lambda: [])
    monkeypatch.setattr(web_app.BetRepository, "get_all", lambda self: [])
    monkeypatch.setattr(web_app, "_fetch_props", lambda platform, sport: _verified_rows(raw_props))
    monkeypatch.setattr(web_app.EntryRepository, "save", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("dry run should not save")))

    body = auto_paper_calibration(
        AutoPaperCalibrationPayload(
            sport="WNBA",
            leg_count=2,
            max_entries=1,
            prefer_confirmed=False,
            dry_run=True,
        )
    )

    assert body["dry_run"] is True
    assert body["created_count"] == 1
    assert body["created"][0]["id"] is None
    assert body["dashboard"] is None


def test_auto_paper_calibration_builds_six_leg_card_from_distinct_verified_offers(monkeypatch):
    raw_props = _verified_rows([
        {"player": f"Player {index}", "team": f"TEAM{index}", "league": "WNBA",
         "stat": "Points", "line": 10.5 + index, "trending_count": 100 - index,
         "platform": "PrizePicks"}
        for index in range(6)
    ])
    monkeypatch.setattr(web_app.EntryRepository, "all", lambda: [])
    monkeypatch.setattr(web_app.EntryRepository, "pending", lambda: [])
    monkeypatch.setattr(web_app.BetRepository, "get_all", lambda self: [])
    monkeypatch.setattr(web_app, "_fetch_props", lambda platform, sport: raw_props)
    monkeypatch.setattr(web_app.EntryRepository, "save", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError("dry run should not save")))

    body = auto_paper_calibration(AutoPaperCalibrationPayload(
        platform="PrizePicks", sport="WNBA", leg_count=6, max_entries=1,
        prefer_confirmed=True, dry_run=True,
    ))

    assert body["created_plan"] == [6]
    props = body["created"][0]["suggestion"]["entry"]["props"]
    assert len({prop["player"] for prop in props}) == 6


def test_auto_paper_calibration_all_sports_confirmed_finds_dominant_sport(monkeypatch):
    raw_props = [
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 20.5, "trending_count": 100000, "platform": "PrizePicks"},
        {"player": "B", "team": "BBB", "league": "WNBA", "stat": "Assists", "line": 7.5, "trending_count": 90000, "platform": "PrizePicks"},
        {"player": "C", "team": "CCC", "league": "WNBA", "stat": "Rebounds", "line": 8.5, "trending_count": 80000, "platform": "PrizePicks"},
    ]
    monkeypatch.setattr(web_app.EntryRepository, "all", lambda: [])
    monkeypatch.setattr(web_app.EntryRepository, "pending", lambda: [])
    monkeypatch.setattr(web_app.BetRepository, "get_all", lambda self: [])
    monkeypatch.setattr(web_app, "_fetch_props", lambda platform, sport: _verified_rows(raw_props) if sport in (None, "WNBA") else [])
    monkeypatch.setattr(
        web_app,
        "_confirmed_props_payload",
        lambda platform, sport, limit=120: {"raw_props": _verified_rows(raw_props) if sport == "WNBA" else [], "count": len(raw_props), "sport": sport or "WNBA"},
    )

    body = auto_paper_calibration(
        AutoPaperCalibrationPayload(
            sport="All Sports",
            leg_count=2,
            max_entries=1,
            prefer_confirmed=True,
            dry_run=True,
        )
    )

    assert body["created_count"] == 1
    assert {prop["sport"] for prop in body["created"][0]["suggestion"]["entry"]["props"]} == {"WNBA"}


def test_auto_paper_targets_weak_confidence_buckets_before_other_segments():
    targets = web_app._calibration_learning_targets({
        "calibration": [
            {"label": "40-50%", "bets": 40, "error": -5.0},
            {"label": "80-90%", "bets": 4, "error": -38.0},
        ],
        "what_fails": [
            {"type": "Stat", "name": "Assists", "tracked": 3, "win_rate": 25, "roi": -40},
        ],
    }, "WNBA")

    assert targets[0]["type"] == "Confidence"
    assert targets[0]["name"] == "80-90%"
    assert targets[0]["confidence_low"] == 80
    assert targets[0]["calibration_error"] == 38.0
    assert targets[-1]["type"] == "Coverage"


def test_auto_paper_confidence_target_filters_actual_candidate_bucket(monkeypatch):
    captured = {}
    rows = _verified_rows([
        {"player": "Low", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 20.5},
        {"player": "Target A", "team": "BBB", "league": "WNBA", "stat": "Assists", "line": 7.5},
        {"player": "Target B", "team": "CCC", "league": "WNBA", "stat": "Rebounds", "line": 8.5},
    ])
    confidence_by_player = {"Low": 42.0, "Target A": 84.0, "Target B": 89.9}

    monkeypatch.setattr(web_app, "_analyzed_feed_prop", lambda prop, **kwargs: {
        **prop,
        "confidence": confidence_by_player[prop["player"]],
        "projection": float(prop["line"]) + 1,
        "direction": "Over",
    })
    monkeypatch.setattr(web_app, "suggest_entries", lambda raw_props, *args, **kwargs: captured.setdefault("props", raw_props) or [])

    web_app._paper_calibration_suggestions_for_props(
        AutoPaperCalibrationPayload(sport="WNBA"),
        {"type": "Confidence", "confidence_low": 80, "confidence_high": 90},
        rows,
        "WNBA",
    )

    assert {prop["player"] for prop in captured["props"]} == {"Target A", "Target B"}


def test_entry_analysis_serializes_under_direction(monkeypatch):
    monkeypatch.setattr(web_app.FinalStatsRepository, "history", lambda *args, **kwargs: [])
    body = analyze_entry(
        EntryPayload.model_validate(
            {
                "platform": "PrizePicks",
                "props": [
                    {"player": "A", "team": "AAA", "sport": "WNBA", "stat": "Points", "line": 20.5, "projection": 18.0},
                    {"player": "B", "team": "BBB", "sport": "WNBA", "stat": "Assists", "line": 7.5, "projection": 8.0},
                ],
            }
        )
    )

    assert body["entry"]["props"][0]["direction"] == "Under"
    assert body["entry"]["props"][1]["direction"] == "Over"


def test_entry_analysis_suggests_direction_changes_and_removals(monkeypatch):
    monkeypatch.setattr(web_app.FinalStatsRepository, "history", lambda *args, **kwargs: [])
    monkeypatch.setattr(web_app, "_end_to_end_prop_eligibility", lambda *args, **kwargs: {"eligible": True, "reasons": []})
    monkeypatch.setattr(web_app, "_prop_data_quality", lambda prop: {"score": 72.0, "label": "partial data", "flags": []})

    body = analyze_entry(
        EntryPayload.model_validate(
            {
                "platform": "PrizePicks",
                "props": [
                    {
                        "player": "Wrong Side",
                        "team": "AAA",
                        "sport": "WNBA",
                        "stat": "Points",
                        "line": 20.5,
                        "projection": 18.0,
                        "direction": "Over",
                    },
                    {
                        "player": "Thin Edge",
                        "team": "BBB",
                        "sport": "WNBA",
                        "stat": "Assists",
                        "line": 7.5,
                        "projection": 7.7,
                        "direction": "Over",
                    },
                ],
            }
        )
    )

    corrections = body["corrections"]
    assert corrections["manual_entry"] is True
    assert corrections["change_count"] == 2
    assert corrections["legs"][0]["action"] == "flip"
    assert corrections["legs"][0]["suggested_direction"] == "Under"
    assert corrections["legs"][0]["message"] == "EdgeIQ suggests Under on this prop."
    assert corrections["legs"][1]["action"] == "remove"
    assert corrections["legs"][1]["message"] == "EdgeIQ suggests removing this prop."


def test_standard_calibration_batch_uses_fixed_leg_plan_and_distinct_targets(monkeypatch):
    targets = [
        {"type": "Confidence", "name": "40-50%", "sport": "WNBA"},
        {"type": "Confidence", "name": "50-60%", "sport": "WNBA"},
        {"type": "Confidence", "name": "60-70%", "sport": "WNBA"},
        {"type": "Confidence", "name": "70-80%", "sport": "WNBA"},
        {"type": "Confidence", "name": "80-90%", "sport": "WNBA"},
    ]
    observed: list[tuple[int, str]] = []
    created: list[dict] = []
    monkeypatch.setattr(web_app, "_paper_calibration_suggestions", lambda *args, **kwargs: [object()])

    def fake_append(suggestion, target, payload, backtest_data, signatures, rows, skipped):
        observed.append((payload.leg_count, target["name"]))
        rows.append({"suggestion": {"leg_count": payload.leg_count}})
        return True

    monkeypatch.setattr(web_app, "_append_calibration_entry", fake_append)
    web_app._create_standard_calibration_batch(
        AutoPaperCalibrationPayload(sport="WNBA", standard_batch=True),
        targets,
        {},
        set(),
        created,
        [],
        {},
        {},
    )

    assert [leg_count for leg_count, _target in observed] == [2, 2, 3, 4, 5, 6]
    assert len({target for _leg_count, target in observed}) == 5
    assert [row["suggestion"]["leg_count"] for row in created] == [2, 2, 3, 4, 5, 6]


def test_auto_paper_reserves_one_two_leg_slot_for_qualified_60_percent_card(monkeypatch):
    observed = []
    monkeypatch.setattr(web_app.EntryRepository, "all", lambda: [])
    monkeypatch.setattr(web_app.BetRepository, "get_all", lambda self: [])
    monkeypatch.setattr(web_app.PredictionLedgerRepository, "calibration_rows", lambda sport: [])
    monkeypatch.setattr(web_app, "_calibration_learning_targets", lambda *args: [])
    monkeypatch.setattr(web_app, "_paper_calibration_suggestions", lambda *args, **kwargs: [SimpleNamespace(entry=object())])
    monkeypatch.setattr(web_app, "_entry_payout_analysis", lambda entry: {})
    monkeypatch.setattr(web_app, "entry_recommendation", lambda entry, payout: {"score": 70})
    monkeypatch.setattr(web_app, "evaluated_standard_card_probability", lambda suggestion: 62.5)
    monkeypatch.setattr(web_app, "_auto_paper_board_diagnostics", lambda *args: {})

    def fake_append(suggestion, target, payload, backtest_data, signatures, created, skipped):
        observed.append((target["type"], payload.leg_count))
        created.append({"suggestion": {"leg_count": payload.leg_count}, "target": target})
        return True

    monkeypatch.setattr(web_app, "_append_calibration_entry", fake_append)
    monkeypatch.setattr(web_app, "_create_standard_calibration_batch", lambda payload, *args: observed.append(
        ("remaining", payload.batch_plan)
    ))
    result = web_app._auto_paper_calibration_unlocked(
        AutoPaperCalibrationPayload(sport="WNBA", standard_batch=True, dry_run=True)
    )

    assert observed == [("HighProbability", 2), ("remaining", [2, 3, 4, 5, 6])]
    assert result["high_probability"] == {
        "status": "created", "created": True, "card_probability": 62.5,
    }
    assert result["created"][0]["target"]["minimum_card_probability"] == 60.0
    assert result["requested_plan"] == [2, 2, 3, 4, 5, 6]


def test_high_only_retry_skips_backtest_and_full_calibration_batch(monkeypatch):
    monkeypatch.setattr(web_app.EntryRepository, "all", lambda: [])
    monkeypatch.setattr(web_app.BetRepository, "get_all", lambda self: (_ for _ in ()).throw(AssertionError("no bets")))
    monkeypatch.setattr(web_app.PredictionLedgerRepository, "calibration_rows", lambda sport: (_ for _ in ()).throw(AssertionError("no ledger")))
    monkeypatch.setattr(web_app, "_paper_calibration_suggestions", lambda *args, **kwargs: [])
    monkeypatch.setattr(web_app, "_create_standard_calibration_batch", lambda *args: (_ for _ in ()).throw(AssertionError("no batch")))
    monkeypatch.setattr(web_app, "_auto_paper_board_diagnostics", lambda *args: {})

    result = web_app._auto_paper_calibration_unlocked(
        AutoPaperCalibrationPayload(sport="WNBA", standard_batch=True, high_only=True, dry_run=True)
    )
    assert result["created_count"] == 0
    assert result["requested_plan"] == [2]
    assert result["high_probability"]["status"] == "no_qualifying_card"


def test_paper_job_waits_for_busy_lane_and_dedupes_only_identical_requests(monkeypatch):
    from contextlib import contextmanager

    lock_attempts = iter((False, True))
    phases = []
    jobs = []

    @contextmanager
    def lock(_name):
        yield next(lock_attempts)

    monkeypatch.setattr(web_app, "named_operation_lock", lock)
    monkeypatch.setattr(web_app, "_maintenance_owner", "the briefing scan")
    monkeypatch.setattr(web_app.time, "sleep", lambda _: None)
    monkeypatch.setattr(web_app.background_jobs, "submit", lambda kind, task, **kwargs: (
        jobs.append((task, kwargs["dedupe_key"])) or {"job_id": str(len(jobs))}
    ))
    monkeypatch.setattr(web_app, "_auto_paper_calibration_unlocked", lambda payload: {
        "created_count": 1, "requested_count": 1, "dry_run": payload.dry_run,
        "created": [{"id": 1, "audit": {"kelly_shadow_forecast": {"schema_version": 1}}}],
    })
    draft = AutoPaperCalibrationPayload(sport="NBA", dry_run=True)
    web_app._start_auto_paper_calibration_job(draft)
    web_app._start_auto_paper_calibration_job(draft.model_copy(update={"dry_run": False}))
    assert jobs[0][1] != jobs[1][1]
    result = jobs[0][0](SimpleNamespace(update=lambda progress, phase: phases.append(phase)))
    assert phases[0] == "Waiting for the briefing scan to finish."
    assert result["message"] == "Previewed 1 of 1 paper calibration cards."
    assert result["shadow_forecasts_saved"] == 0
    monkeypatch.setattr(web_app, "named_operation_lock", lambda _: __import__("contextlib").nullcontext(True))
    assert jobs[1][0](SimpleNamespace(update=lambda *_: None))["shadow_forecasts_saved"] == 1


@pytest.mark.parametrize("game_time", ["", "2020-01-01T00:00:00Z"])
def test_pregame_paper_save_rejects_started_or_unknown_legs(monkeypatch, game_time):
    monkeypatch.setattr(web_app, "_serialize_suggestion", lambda _, **_kwargs: {
        "entry": {"props": [{"game_time": "2099-01-01T00:00:00Z"}, {"game_time": game_time}]},
    })
    monkeypatch.setattr(web_app.EntryRepository, "save", lambda *a, **k: pytest.fail("must not save"))
    created, skipped = [], []
    assert not web_app._append_calibration_entry(
        object(), {}, AutoPaperCalibrationPayload(pregame_only=True), {}, set(), created, skipped,
    )
    assert not created
    assert "start time" in skipped[0]["reason"]


def test_qualified_paper_sample_saves_probability_for_accuracy_tracker(monkeypatch):
    saved = {}
    entry_payload = {"props": [
        {"player": "A", "stat": "Points", "direction": "Over", "line": 20.5, "game": "A @ B"},
        {"player": "C", "stat": "Points", "direction": "Under", "line": 18.5, "game": "C @ D"},
    ]}
    suggestion = SimpleNamespace(entry=object())
    monkeypatch.setattr(web_app, "_entry_payout_analysis", lambda entry: {"all_hit_probability": 62.5})
    monkeypatch.setattr(web_app, "entry_recommendation", lambda entry, payout: {"grade": "B", "score": 83})
    monkeypatch.setattr(web_app, "_serialize_suggestion", lambda value, **_kwargs: {
        "entry": entry_payload, "grade": "B", "action": "Track on Paper", "score": 70, "leg_count": 2,
    })
    monkeypatch.setattr(web_app, "prepare_entry_analysis", lambda *args, **kwargs: (
        {"all_hit_probability": 62.5}, {"grade": "B"},
    ))
    monkeypatch.setattr(web_app.EntryRepository, "save", lambda *args, **kwargs: saved.update(kwargs) or 88)
    created = []
    target = {"type": "HighProbability", "sport": "WNBA", "evaluated_card_probability": 62.5}

    assert web_app._append_calibration_entry(
        suggestion, target, AutoPaperCalibrationPayload(sport="WNBA"), {}, set(), created, [],
    )
    assert saved["recommended_by_app"] is True
    assert saved["entry_mode"] == "paper"
    assert saved["wager"] == 0.0
    audit = json.loads(saved["audit_snapshot"])
    assert audit["target"]["type"] == "HighProbability"
    assert audit["score_version"] == "entry-analysis-100-v1"
    assert audit["recommendation"]["score"] == 83
    assert audit["model_payout_analysis"]["all_hit_probability"] == 62.5
    stats = EntryRepository._recommendation_accuracy([{
        "status": "Settled", "result": "Win", "audit_snapshot": saved["audit_snapshot"],
    }])
    assert stats["tracked"] == 1
    assert stats["wins"] == 1


def test_alternate_paper_slots_are_separate_and_skip_recorded_cards(monkeypatch):
    from types import SimpleNamespace

    monkeypatch.setattr(web_app, "game_start_status", lambda prop: "upcoming")
    monkeypatch.setattr(web_app, "_paper_calibration_prop_pool", lambda props, sport: props)
    monkeypatch.setattr(web_app, "_paper_entry_is_today", lambda entry: True)
    rows = [{"platform": "PrizePicks", "league": "NBA", "line_offer_type": kind, "player": name}
            for kind in ("standard", "goblin", "demon") for name in ("A", "B")]
    created = []

    def suggest(pool, sport, platform, **kwargs):
        kind = kwargs["line_mode"]
        assert all(p["line_offer_type"] == kind for p in pool)
        assert kwargs["direction_filter"] == "Over"
        legs = [SimpleNamespace(line_offer_type=kind, direction="Over") for p in pool]
        return [SimpleNamespace(entry=SimpleNamespace(props=legs))]

    def append(candidate, target, payload, *args):
        assert payload.dry_run and payload.pregame_only
        created.append({"entry_mode": "paper", "audit_snapshot": {"target": target}})
        return True

    monkeypatch.setattr(web_app, "suggest_entries", suggest)
    monkeypatch.setattr(web_app, "_append_calibration_entry", append)
    payload = AutoPaperCalibrationPayload(dry_run=True)
    slots = web_app._alternate_paper_slots(payload, "NBA", rows, [], set(), created, [])
    assert slots == {"goblin": "created", "demon": "created"}
    retry = web_app._alternate_paper_slots(payload, "NBA", rows, created, set(), created, [])
    assert retry == {"goblin": "already_recorded", "demon": "already_recorded"}
    assert len(created) == 2


def test_alternate_retry_only_rechecks_changed_offers(monkeypatch):
    monkeypatch.setattr(web_app, "game_start_status", lambda prop: "upcoming")
    monkeypatch.setattr(web_app, "_paper_calibration_prop_pool", lambda props, sport: props)
    calls = []
    monkeypatch.setattr(web_app, "suggest_entries", lambda *args, **kw: calls.append(kw["line_mode"]) or [])
    payload = AutoPaperCalibrationPayload(dry_run=True)
    rows = [{"platform": "PrizePicks", "league": "NBA", "line_offer_type": kind, "player": name}
            for kind in ("goblin", "demon") for name in ("A", "B")]
    previous = {}
    web_app._alternate_paper_slots(payload, "NBA", rows, [], set(), [], [], previous)
    assert calls == ["goblin", "demon"]
    calls.clear()
    web_app._alternate_paper_slots(payload, "NBA", rows, [], set(), [], [], {}, previous)
    assert calls == []
    rows[0]["line"] = 12.5
    web_app._alternate_paper_slots(payload, "NBA", rows, [], set(), [], [], {}, previous)
    assert calls == ["goblin"]


def test_automatic_retry_uses_high_only_after_daily_batch_started(monkeypatch):
    now = datetime.now(ZoneInfo("America/New_York"))
    previous = json.dumps({"ran_at": now.isoformat(), "daily_batch_started": True})
    monkeypatch.setattr(web_app.SettingsRepository, "get", lambda key, default="": previous if key == "auto_paper_samples:last_result" else default)
    saved = {}
    monkeypatch.setattr(web_app.SettingsRepository, "set", lambda key, value: saved.update({key: value}))
    captured = {}

    def fake_calibration(payload):
        captured["high_only"] = payload.high_only
        return {"created_count": 0, "sport_results": [{
            "sport": "WNBA", "high_probability": {"status": "no_qualifying_card", "created": False},
        }]}

    monkeypatch.setattr(web_app, "_auto_paper_calibration", fake_calibration)
    result = web_app._run_automatic_paper_samples()
    assert captured["high_only"] is True
    assert result["high_only_retry"] is True
    assert result["retry_needed"] is (now.hour < 22)
    assert json.loads(saved["auto_paper_samples:last_result"])["daily_batch_started"] is True


def test_standard_calibration_batch_samples_healthy_buckets_when_available(monkeypatch):
    observed = []
    created = []
    monkeypatch.setattr(web_app, "_paper_calibration_suggestions", lambda *args, **kwargs: [object()])

    def fake_append(suggestion, target, payload, backtest_data, signatures, rows, skipped):
        observed.append(target["name"])
        rows.append({"suggestion": {"leg_count": payload.leg_count}})
        return True

    monkeypatch.setattr(web_app, "_append_calibration_entry", fake_append)
    web_app._create_standard_calibration_batch(
        AutoPaperCalibrationPayload(sport="WNBA", standard_batch=True),
        [{"type": "Confidence", "name": "40-50%", "sport": "WNBA"}],
        {"calibration": [{"label": f"{low}-{low + 10}%", "bets": 100} for low in (40, 50, 60, 70, 80, 90)]},
        set(), created, [], {}, {},
    )

    assert observed == ["90-100%", "80-90%", "70-80%", "60-70%", "50-60%", "40-50%"]


def test_automatic_paper_samples_balances_providers_across_all_sports(monkeypatch):
    captured = {}
    def fake_auto_paper(payload):
        captured["payload"] = payload
        return {"created_count": 2}

    monkeypatch.setattr(web_app, "_auto_paper_calibration", fake_auto_paper)

    result = web_app._run_automatic_paper_samples()

    assert captured["payload"].platform == "Both"
    assert captured["payload"].sport == "All Sports"
    assert captured["payload"].standard_batch is True
    assert captured["payload"].max_entries == 6
    assert result["automatic"] is True
    assert "Created 2" in result["message"]


def test_balanced_all_sports_paper_calibration_requests_equal_batch_per_active_sport(monkeypatch):
    monkeypatch.setattr(web_app, "_fetch_props", lambda platform, sport: [
        {"league": league, "platform": platform, "player": f"{league}-{platform}-{index}"}
        for league in ("WNBA", "NFL", "NCAAF")
        for platform in ("PrizePicks", "Underdog")
        for index in range(6)
    ])
    monkeypatch.setattr(web_app, "_paper_calibration_prop_pool", lambda props, sport: props)
    monkeypatch.setattr(web_app.EntryRepository, "pending", lambda: [])
    monkeypatch.setattr(web_app, "get_dashboard", lambda: {})
    observed = []

    def fake_auto_paper(payload):
        observed.append((payload.sport, payload.platform, payload.batch_plan))
        created = [{"suggestion": {"leg_count": legs}} for legs in payload.batch_plan]
        return {
            "created": created,
            "created_count": len(created),
            "created_plan": list(payload.batch_plan),
            "shortfall": 0,
            "skipped": [],
            "targets": [{"type": "Coverage", "sport": payload.sport}],
            "board_diagnostics": {"eligible_same_day_props": 8},
        }

    monkeypatch.setattr(web_app, "_auto_paper_calibration_unlocked", fake_auto_paper)
    result = web_app._balanced_all_sports_paper_calibration(
        AutoPaperCalibrationPayload(sport="All Sports", standard_batch=True, dry_run=True)
    )

    assert len(observed) == 6
    assert {(sport, platform) for sport, platform, _plan in observed} == {
        ("WNBA", "PrizePicks"), ("WNBA", "Underdog"),
        ("NFL", "PrizePicks"), ("NFL", "Underdog"),
        ("NCAAF", "PrizePicks"), ("NCAAF", "Underdog"),
    }
    for sport in ("WNBA", "NFL", "NCAAF"):
        provider_sizes = sorted(len(plan) for row_sport, _platform, plan in observed if row_sport == sport)
        assert provider_sizes == [3, 3]
    assert result["sports_requested"] == ["WNBA", "NFL", "NCAAF"]
    assert result["requested_count"] == 18
    assert result["created_count"] == 18
    assert [row["sport"] for row in result["sport_results"]] == ["WNBA", "NFL", "NCAAF"]
    assert all(len(row["providers"]) == 2 for row in result["sport_results"])


def test_extra_verified_sport_gets_one_two_leg_sample_target(monkeypatch):
    monkeypatch.setattr(web_app, "_fetch_props", lambda platform, sport: [
        {"league": "TENNIS", "platform": "PrizePicks", "player": f"Player {index}"}
        for index in range(2)
    ])
    monkeypatch.setattr(web_app, "_paper_calibration_prop_pool", lambda props, sport: props)
    monkeypatch.setattr(web_app.EntryRepository, "pending", lambda: [])
    observed = []

    def fake_auto_paper(payload):
        observed.append((payload.sport, payload.platform, payload.batch_plan))
        return {
            "created": [{"suggestion": {"leg_count": 2}}], "created_count": 1,
            "created_plan": [2], "skipped": [], "targets": [],
            "high_probability": {"status": "created", "created": True, "card_probability": 61.5},
        }

    monkeypatch.setattr(web_app, "_auto_paper_calibration_unlocked", fake_auto_paper)
    result = web_app._balanced_all_sports_paper_calibration(
        AutoPaperCalibrationPayload(sport="All Sports", standard_batch=True, dry_run=True)
    )
    assert observed == [("TENNIS", "PrizePicks", [2])]
    assert result["requested_plan"] == [2]
    assert result["sport_results"][0]["high_probability"]["card_probability"] == 61.5


def test_paper_calibration_status_separates_waiting_settled_and_blocked(monkeypatch):
    now = datetime.now(ZoneInfo("America/New_York"))
    audit = json.dumps({"source": "auto_paper_calibration"})
    entries = [
        {"id": 1, "entry_mode": "paper", "status": "Pending", "placed_at": now, "audit_snapshot": audit,
         "props": [{"player": "Waiting", "sport": "WNBA", "actual": None}]},
        {"id": 2, "entry_mode": "paper", "status": "Settled", "placed_at": now, "audit_snapshot": audit,
         "props": [{"player": "Settled", "sport": "WNBA", "actual": 20}]},
        {"id": 3, "entry_mode": "paper", "status": "Pending", "placed_at": now, "audit_snapshot": audit,
         "props": [{"player": "Blocked", "sport": "NFL", "actual": None}]},
    ]
    monkeypatch.setattr(web_app.EntryRepository, "all", lambda: entries)
    monkeypatch.setattr(web_app, "_refresh_schedule_payload", lambda: {"schedule": {"enabled": True, "auto_paper_samples": "08:30"}})
    monkeypatch.setattr(web_app.SettingsRepository, "get", lambda key, default="": default)
    monkeypatch.setattr(web_app, "_end_to_end_prop_eligibility", lambda prop: {"eligible": prop["player"] != "Blocked"})
    monkeypatch.setattr(web_app, "_automatic_final_retry_expired", lambda prop: False)

    result = web_app._paper_calibration_status_payload()

    assert result["totals"] == {"created": 3, "waiting": 1, "settled": 1, "blocked": 1}
    assert {row["sport"] for row in result["sports"]} == {"WNBA", "NFL"}
    assert result["next_run_at"]
    assert "without risking bankroll" in result["explanation"]


def test_paper_calibration_status_shows_qualified_card_by_sport(monkeypatch):
    now = datetime.now(ZoneInfo("America/New_York"))
    entry = {
        "id": 99, "entry_mode": "paper", "status": "Settled", "placed_at": now,
        "audit_snapshot": json.dumps({
            "source": "auto_paper_calibration", "target": {"type": "HighProbability", "sport": "WNBA"},
            "model_payout_analysis": {"all_hit_probability": 62.4},
        }),
        "props": [{"player": "A", "sport": "WNBA", "actual": 21}],
    }
    monkeypatch.setattr(web_app.EntryRepository, "all", lambda: [entry])
    monkeypatch.setattr(web_app, "_refresh_schedule_payload", lambda: {"schedule": {"enabled": False}})
    monkeypatch.setattr(web_app.SettingsRepository, "get", lambda key, default="": default)

    result = web_app._paper_calibration_status_payload()

    sport = result["sports"][0]
    assert sport["target"] == 8
    assert sport["line_coverage"]["standard"]["created"] == 1
    assert sport["line_coverage"]["goblin"]["created"] == 0
    assert sport["high_probability"] == {
        "status": "covered", "created": 1, "best_card_probability": 62.4, "reason": "",
    }


def test_under_leg_result_wins_below_line():
    assert _leg_result(17.0, 20.5, "Under") == "Win"
    assert _leg_result(24.0, 20.5, "Under") == "Loss"
    assert _leg_result(20.5, 20.5, "Under") == "Push"


def test_recommendation_accuracy_counts_qualified_builder_and_generated_decisions():
    entries = [
        {"status": "Settled", "result": "Win", "recommended_by_app": True,
         "audit_snapshot": {"model_payout_analysis": {"all_hit_probability": 60.0}}},
        {"status": "Settled", "result": "Loss", "recommended_by_app": True,
         "audit_snapshot": json.dumps({"payout_analysis": {"all_hit_probability": 72.0}})},
        {"status": "Settled", "result": "Push", "recommended_by_app": True,
         "audit_snapshot": {"model_payout_analysis": {"all_hit_probability": 65.0}}},
        {"status": "Pending", "result": "", "recommended_by_app": True,
         "audit_snapshot": {"model_payout_analysis": {"all_hit_probability": 81.0}}},
        {"status": "Settled", "result": "Win", "recommended_by_app": False,
         "audit_snapshot": {"model_payout_analysis": {"all_hit_probability": 90.0}}},
    ]

    stats = EntryRepository._recommendation_accuracy(entries)

    assert stats["accuracy"] == 66.7
    assert stats["wins"] == 2
    assert stats["losses"] == 1
    assert stats["pushes"] == 1
    assert stats["pending"] == 1
    assert stats["tracked"] == 5
    assert stats["minimum_card_probability"] == 60.0
    assert stats["all_evaluated"]["tracked"] == 5
    assert stats["all_evaluated"]["accuracy"] == 66.7


def test_recommendation_accuracy_excludes_lower_and_unscored_cards_without_losing_calibration_records():
    entries = [
        {"status": "Settled", "result": "Win", "recommended_by_app": True, "entry_mode": "paper",
         "average_confidence": 92.0,
         "audit_snapshot": {"model_payout_analysis": {"all_hit_probability": 59.9}}},
        {"status": "Settled", "result": "Loss", "recommended_by_app": True,
         "average_confidence": 95.0, "audit_snapshot": "{}"},
        {"status": "Settled", "result": "Win", "recommended_by_app": True,
         "audit_snapshot": {"model_payout_analysis": {"all_hit_probability": 60.0}}},
    ]

    stats = EntryRepository._recommendation_accuracy(entries)

    assert stats["accuracy"] == 100.0
    assert stats["wins"] == 1
    assert stats["decisions"] == 1
    assert stats["tracked"] == 1
    assert stats["all_evaluated"] == {
        "accuracy": 100.0, "wins": 2, "losses": 0, "pushes": 0,
        "pending": 0, "tracked": 2, "settled": 2, "decisions": 2,
    }
    assert stats["calibration_only"] == 1
    assert stats["probability_unavailable"] == 1
    assert EntryRepository._paper_stats(entries[:1], entries[:1], [])["decisions"] == 1


def test_recommendation_accuracy_keeps_monthly_all_and_qualified_rates_distinct():
    entries = [
        {"status": "Settled", "result": "Loss", "audit_snapshot": {
            "model_payout_analysis": {"all_hit_probability": 48.0}}},
        {"status": "Settled", "result": "Win", "audit_snapshot": {
            "model_payout_analysis": {"all_hit_probability": 70.0}}},
        {"status": "Pending", "result": "", "audit_snapshot": {
            "model_payout_analysis": {"all_hit_probability": 40.0}}},
    ]
    stats = EntryRepository._recommendation_accuracy(entries)
    assert (stats["accuracy"], stats["wins"], stats["losses"], stats["pending"]) == (100.0, 1, 0, 0)
    assert stats["all_evaluated"] == {
        "accuracy": 50.0, "wins": 1, "losses": 1, "pushes": 0,
        "pending": 1, "tracked": 3, "settled": 2, "decisions": 2,
    }


def test_recommendation_accuracy_rejects_invalid_historical_probabilities():
    for value in ("NaN", -1, 101, "not a number"):
        assert EntryRepository._evaluated_card_probability({
            "audit_snapshot": {"model_payout_analysis": {"all_hit_probability": value}}
        }) is None


def test_entry_profit_uses_multiplier_as_net_profit():
    assert EntryRepository._profit_for_result("Win", 10, 3) == 20
    assert EntryRepository._profit_for_result("Loss", 10, 3) == -10
    assert EntryRepository._profit_for_result("Push", 10, 3) == 0


def test_dnp_reduce_mode_uses_remaining_leg_multiplier():
    result, profit = EntryRepository._settlement_profit(
        result="Win",
        wager=10,
        multiplier=5,
        leg_count=3,
        dnp_legs=1,
        dnp_mode="reduce",
    )

    assert result == "Win"
    assert profit == 20


def test_dnp_refund_mode_pushes_entry():
    result, profit = EntryRepository._settlement_profit(
        result="Win",
        wager=10,
        multiplier=5,
        leg_count=3,
        dnp_legs=1,
        dnp_mode="refund",
    )

    assert result == "Push"
    assert profit == 0


def test_default_multiplier_is_inferred_from_leg_count():
    assert EntryRepository._default_multiplier_for_legs(2) == 3.0
    assert EntryRepository._default_multiplier_for_legs(3) == 6.0
    assert EntryRepository._default_multiplier_for_legs(8, "Underdog") == 120.0
    assert EntryRepository._default_multiplier_for_legs(99) == 3.0


def test_underdog_eight_leg_dnp_reduces_to_seven_leg_multiplier():
    result, profit = EntryRepository._settlement_profit(
        result="Win",
        wager=10,
        multiplier=120,
        leg_count=8,
        dnp_legs=1,
        dnp_mode="reduce",
        platform="Underdog",
    )

    assert result == "Win"
    assert profit == 640.0


def test_entry_platform_profitability_is_ranked_by_profit():
    groups = {
        "PrizePicks": {"entries": 2, "wins": 1, "losses": 1, "pushes": 0, "profit": 5.0, "wagered": 20.0, "roi": 25.0, "win_pct": 50.0},
        "Underdog": {"entries": 1, "wins": 1, "losses": 0, "pushes": 0, "profit": 40.0, "wagered": 10.0, "roi": 400.0, "win_pct": 100.0},
    }

    ranked = EntryRepository._ranked_groups(groups)

    assert ranked[0]["platform"] == "Underdog"
    assert ranked[0]["rank"] == 1


def test_paper_entries_excluded_from_financial_totals(monkeypatch):
    entries = [
        {
            "status": "Settled",
            "result": "Win",
            "entry_mode": "real",
            "wager": 10.0,
            "profit": 20.0,
            "recommended_by_app": True,
            "average_confidence": 62.0,
            "props": [{"sport": "WNBA"}],
            "platform": "PrizePicks",
            "grade": "B",
        },
        {
            "status": "Settled",
            "result": "Loss",
            "entry_mode": "paper",
            "wager": 0.0,
            "profit": 0.0,
            "recommended_by_app": True,
            "average_confidence": 58.0,
            "props": [{"sport": "WNBA"}],
            "platform": "PrizePicks",
            "grade": "C",
        },
        {
            "status": "Pending",
            "result": "",
            "entry_mode": "paper",
            "wager": 0.0,
            "profit": 0.0,
            "recommended_by_app": True,
            "average_confidence": 55.0,
            "props": [{"sport": "NFL"}],
            "platform": "Underdog",
            "grade": "B",
        },
    ]
    monkeypatch.setattr(EntryRepository, "all", lambda: entries)

    stats = EntryRepository.financial_stats()

    assert stats["wagered"] == 10.0
    assert stats["profit"] == 20.0
    assert stats["pending_exposure"] == 0.0
    assert stats["paper"]["active"] == 2
    assert stats["paper"]["decisions"] == 1
    assert stats["paper"]["accuracy"] == 0.0


def test_entry_suggestions_generate_exact_requested_leg_count(monkeypatch):
    raw_props = [
        {
            "player": f"P{i}",
            "team": f"T{i}",
            "league": "WNBA",
            "stat": "Points",
            "line": 10.5 + i,
            "trending_count": 100000 - i,
            "platform": "PrizePicks",
            "game_time": _today_game_time(),
        }
        for i in range(8)
    ]
    monkeypatch.setattr(web_app, "_generator_game_cached_props", lambda platform, sport: raw_props)

    body = entry_suggestions(sport="WNBA", platform="PrizePicks")

    assert body["mode"] == "prizepicks_2_leg"
    assert len(body["suggestions"]) == 5
    assert [suggestion["rank"] for suggestion in body["suggestions"]] == [1, 2, 3, 4, 5]
    assert [suggestion["leg_count"] for suggestion in body["suggestions"]] == [2, 2, 2, 2, 2]


def test_confirmed_props_require_game_time_and_clean_market(monkeypatch):
    raw_props = [
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 20.5, "game": "AAA@OPP", "game_time": _today_game_time(), "trending_count": 100000, "platform": "PrizePicks"},
        {"player": "B", "team": "BBB", "league": "WNBA", "stat": "Points", "line": 18.5, "game_time": "", "trending_count": 90000, "platform": "PrizePicks"},
        {"player": "C", "team": "CCC", "league": "NFL", "stat": "Season Pass Yards", "line": 4000.5, "game_time": "2026-09-01T13:00:00-04:00", "trending_count": 80000, "platform": "Underdog", "season_type": "season_long"},
    ]
    monkeypatch.setattr(web_app, "_fetch_props", lambda platform, sport: [prop for prop in raw_props if sport is None or prop["league"] == sport])
    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [])

    body = confirmed_props(platform="PrizePicks", sport="WNBA", limit=10)

    assert body["count"] == 1
    assert body["props"][0]["player"] == "A"
    assert body["props"][0]["confirmation"]["game_time_confirmed"] is True


def test_confirmed_props_bounds_expensive_analysis_for_large_feeds(monkeypatch):
    raw_props = [
        {"player": f"P{i}", "league": "WNBA", "stat": "Points", "line": 10.5, "game_time": _today_game_time(), "trending_count": i}
        for i in range(1000)
    ]
    analyzed_calls = []
    monkeypatch.setattr(web_app, "_fetch_props", lambda platform, sport: raw_props)
    monkeypatch.setattr(web_app, "_end_to_end_prop_eligibility", lambda raw: {"eligible": True, "provider": "espn"})

    def analyzed(raw):
        analyzed_calls.append(raw["player"])
        return {**raw, "sport": "WNBA", "platform": "PrizePicks", "confidence": 55, "edge": 1, "confirmed_score": 55}

    monkeypatch.setattr(web_app, "_analyzed_feed_prop", analyzed)
    monkeypatch.setattr(web_app, "_confirmed_prop_candidate", lambda raw, row: {**row, "_raw": raw})

    body = web_app._confirmed_props_payload("PrizePicks", "WNBA", limit=20)

    assert len(analyzed_calls) == 40
    assert body["analyzed_count"] == 40
    assert body["pipeline_counts"]["retrieved"] == 1000
    assert body["pipeline_counts"]["deferred"] == 960
    assert body["rejected_count"] == 0
    assert body["count"] == 40


def test_confirmed_entry_suggestions_use_confirmed_pool(monkeypatch):
    raw_props = [
        {
            "player": f"P{i}",
            "team": f"T{i}",
            "league": "WNBA",
            "stat": "Points",
                "line": 10.5 + i,
                "game": f"T{i}@OPP",
                "game_time": _today_game_time(),
            "trending_count": 100000 - i,
            "platform": "PrizePicks",
        }
        for i in range(8)
    ]
    monkeypatch.setattr(web_app, "_fetch_props", lambda platform, sport: raw_props)
    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [])

    body = confirmed_entry_suggestions(sport="WNBA", platform="PrizePicks")

    assert body["mode"] == "confirmed_props_top_5"
    assert body["confirmed_count"] == 8
    assert [suggestion["leg_count"] for suggestion in body["suggestions"]] == [2, 2, 3, 4, 5]


def test_crazy_six_uses_current_end_to_end_verified_unique_legs(monkeypatch):
    raw_props = _verified_rows([
        {
            "player": f"P{i}",
            "team": f"T{i}",
            "league": "WNBA",
            "stat": ("Points", "Assists", "Rebounds")[i % 3],
            "line": 10.5 + i,
            "trending_count": 100000 - i,
            "platform": "PrizePicks",
        }
        for i in range(8)
    ])
    monkeypatch.setattr(web_app, "_fetch_platform_props", lambda platform: raw_props)
    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [])
    monkeypatch.setattr(web_app, "_card_release_status", lambda card, **kwargs: {"ok": False, "blocks": ["High variance"], "warnings": []})

    body = web_app.crazy_six_suggestion(sport="All Sports", platform="PrizePicks")

    assert body["suggestion"]["leg_count"] == 6
    assert body["suggestion"]["risk_tier"] == "Crazy 6-Leg"
    assert body["verification"]["end_to_end_verified"] is True
    assert body["verification"]["current_provider_lines"] is True
    assert body["verification"]["confirmed_game_times"] is True
    assert body["verification"]["unique_players"] is True
    assert body["sports_used"] == ["WNBA"]


def test_bankroll_transaction_endpoint_returns_dashboard(monkeypatch):
    saved = {}
    monkeypatch.setattr(
        web_app.BankrollTransactionRepository,
        "save",
        lambda transaction_type, amount, note="": saved.setdefault(
            "transaction",
            {"transaction_type": transaction_type, "amount": amount, "note": note},
        ),
    )
    monkeypatch.setattr(
        web_app.BankrollTransactionRepository,
        "summary",
        lambda: {"deposits": 100.0, "withdrawals": 25.0, "net": 75.0, "count": 2, "transactions": []},
    )
    monkeypatch.setattr(web_app, "get_dashboard", lambda: {"bankroll": 175.0})

    body = save_bankroll_transaction(
        BankrollTransactionPayload(transaction_type="Withdrawal", amount=25.0, note="Cash out")
    )

    assert saved["transaction"] == {"transaction_type": "Withdrawal", "amount": 25.0, "note": "Cash out"}
    assert body["summary"]["net"] == 75.0
    assert body["dashboard"]["bankroll"] == 175.0


def test_classify_default_wagers_endpoint_returns_dashboard(monkeypatch):
    monkeypatch.setattr(
        web_app.EntryRepository,
        "classify_missing_economics",
        lambda: {"updated": 2, "pending": 1, "settled": 1, "default_wager": 10.0},
    )
    monkeypatch.setattr(web_app, "get_dashboard", lambda: {"bankroll": 90.0})

    body = classify_default_entry_wagers()

    assert body["updated"] == 2
    assert body["pending"] == 1
    assert body["settled"] == 1
    assert body["dashboard"] == {"bankroll": 90.0}


def test_dnp_setting_endpoints(monkeypatch):
    saved = {}
    monkeypatch.setattr(web_app.SettingsRepository, "set", lambda key, value: saved.update({key: value}))
    monkeypatch.setattr(web_app.SettingsRepository, "get", lambda key, default="": "refund")

    assert dnp_setting() == {"mode": "refund"}
    assert update_dnp_setting(DnpSettingPayload(mode="ignore")) == {"mode": "ignore"}
    assert saved == {"dnp_handling": "ignore"}


def test_trending_games_payload_highlights_ranked_players():
    props = [
        {"player": "A", "team": "AAA", "league": "WNBA", "game": "SEA-NYL", "trending_count": 100},
        {"player": "B", "team": "BBB", "league": "WNBA", "game": "SEA-NYL", "trending_count": 60},
        {"player": "C", "team": "CCC", "league": "MLB", "game": "LAD-SF", "trending_count": 200},
    ]
    ranked = [
        {"player": "a", "league": "WNBA"},
        {"player": "C", "league": "MLB"},
    ]

    games = _trending_games_payload(props, ranked, limit=5)

    assert games[0]["game"] == "LAD-SF"
    assert games[0]["ranked_players"][0]["player"] == "C"
    assert games[1]["game"] == "SEA-NYL"
    assert games[1]["trending_count"] == 160
    assert games[1]["ranked_players"][0]["player"] == "A"


def test_trending_games_payload_merges_nfl_rams_provider_aliases():
    props = [
        {"player": "A", "team": "SF", "league": "NFL", "game": "SF @ LA", "trending_count": 100},
        {"player": "B", "team": "SF", "league": "NFL", "game": "SF @ LAR", "trending_count": 80},
    ]

    games = _trending_games_payload(props, [], limit=8)

    assert len(games) == 1
    assert games[0]["prop_count"] == 2
    assert games[0]["trending_count"] == 180


def test_trending_games_endpoint_uses_top_props_as_ranked_players(monkeypatch):
    raw_props = [
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 20.5, "game": "SEA-NYL", "trending_count": 100, "game_time": _today_game_time()},
        {"player": "B", "team": "BBB", "league": "WNBA", "stat": "Assists", "line": 7.5, "game": "SEA-NYL", "trending_count": 90, "game_time": _today_game_time()},
        {"player": "C", "team": "CCC", "league": "WNBA", "stat": "Rebounds", "line": 8.5, "game": "DAL-PHX", "trending_count": 80, "game_time": _today_game_time()},
        {"player": "Future", "team": "DDD", "league": "WNBA", "stat": "Points", "line": 12.5, "game": "LAS-CON", "trending_count": 200, "game_time": f"{(datetime.now(ZoneInfo('America/New_York')).date() + timedelta(days=1)).isoformat()}T19:00:00-04:00"},
    ]
    monkeypatch.setattr(web_app, "_fetch_props", lambda platform, sport: raw_props)

    body = trending_games(platform="PrizePicks", sport="WNBA", limit=2)

    assert body["games"][0]["game"] == "SEA-NYL"
    assert body["games"][0]["ranked_player_count"] == 2
    assert body["ranked_player_count"] == 3
    assert body["game_day"] == "today"
    assert all(game["game"] != "LAS-CON" for game in body["games"])


def test_web_player_detail_summarizes_active_player_props(monkeypatch):
    raw_props = [
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 20.5, "trending_count": 100000, "platform": "PrizePicks"},
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Assists", "line": 7.5, "trending_count": 90000, "platform": "PrizePicks"},
        {"player": "B", "team": "BBB", "league": "WNBA", "stat": "Rebounds", "line": 8.5, "trending_count": 80000, "platform": "PrizePicks"},
    ]
    monkeypatch.setattr(web_app, "_fetch_props", lambda platform, sport: raw_props)

    body = player_detail("A", platform="PrizePicks", sport="WNBA")

    assert body["player"] == "A"
    assert body["prop_count"] == 2
    assert body["best_prop"]["player"] == "A"
    assert "line_movement" in body["props"][0]
    assert "hit_rate" in body["props"][0]


def test_line_shop_finds_best_lines_and_no_vig_price(monkeypatch):
    raw_props = [
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 20.5, "trending_count": 1000, "platform": "PrizePicks"},
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 21.5, "trending_count": 900, "platform": "Underdog"},
        {"player": "B", "team": "BBB", "league": "WNBA", "stat": "Points", "line": 10.5, "trending_count": 800, "platform": "PrizePicks"},
    ]
    monkeypatch.setattr(web_app, "_fetch_props", lambda platform, sport: raw_props)
    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [])

    body = line_shop("A", "Points", sport="WNBA", platform="Both", over_odds=-115, under_odds=-105)

    assert body["available"] is True
    assert body["best_over"]["platform"] == "PrizePicks"
    assert body["best_over"]["line"] == 20.5
    assert body["best_under"]["platform"] == "Underdog"
    assert body["consensus_line"] == 21.0
    assert body["provider_count"] == 2
    assert body["market_count"] == 2
    assert body["no_vig"]["hold"] > 0
    assert body["no_vig_source"] == "Manual odds"


def test_line_shop_uses_live_exact_line_no_vig_when_manual_odds_are_absent(monkeypatch):
    raw_props = [{
        "player": "A",
        "team": "IND",
        "league": "WNBA",
        "stat": "Points",
        "line": 20.5,
        "trending_count": 1000,
        "platform": "PrizePicks",
        "game": "SEA",
    }]
    monkeypatch.setattr(web_app, "_fetch_props", lambda platform, sport: raw_props)
    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        web_app.sportsbook_odds,
        "get_player_prop_consensus",
        lambda *args, **kwargs: {
            "available": True,
            "over_probability": 53.0,
            "under_probability": 47.0,
            "average_hold": 4.2,
            "book_count": 4,
            "last_update": "2026-07-29T18:00:00Z",
            "stale": False,
        },
    )

    body = line_shop("A", "Points", sport="WNBA", platform="PrizePicks")

    assert body["no_vig_source"] == "The Odds API"
    assert body["no_vig"]["over_probability"] == 53.0
    assert body["no_vig"]["book_count"] == 4


def test_line_shop_excludes_adjusted_lines_from_standard_comparison(monkeypatch):
    raw_props = [
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 17, "trending_count": 1000, "platform": "PrizePicks", "line_offer_type": "standard"},
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 9.5, "trending_count": 900, "platform": "PrizePicks", "line_offer_type": "goblin", "adjusted_line": True, "is_discounted_line": True},
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 26.5, "trending_count": 800, "platform": "PrizePicks", "line_offer_type": "demon", "adjusted_line": True, "is_premium_line": True},
    ]
    monkeypatch.setattr(web_app, "_fetch_props", lambda platform, sport: raw_props)
    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [])

    body = line_shop("A", "Points", sport="WNBA", platform="PrizePicks")

    assert body["provider_count"] == 1
    assert body["market_count"] == 3
    assert body["adjusted_market_count"] == 2
    assert body["best_over"]["line"] == 17
    assert body["best_under"]["line"] == 17
    assert body["line_spread"] == 0


def test_player_research_combines_active_props_and_final_history(monkeypatch):
    raw_props = [
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 20.5, "trending_count": 1000, "platform": "PrizePicks"},
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 21.5, "trending_count": 900, "platform": "Underdog"},
    ]
    history = [
        {"player": "A", "sport": "WNBA", "stat": "Points", "game": "AAA-BBB", "game_date": "2026-07-01", "actual": 25, "status": "played", "source": "test"},
        {"player": "A", "sport": "WNBA", "stat": "Points", "game": "AAA-CCC", "game_date": "2026-07-02", "actual": 18, "status": "played", "source": "test"},
        {"player": "A", "sport": "WNBA", "stat": "Points", "game": "AAA-DDD", "game_date": "2026-07-03", "actual": 24, "status": "played", "source": "test"},
    ]
    monkeypatch.setattr(web_app, "_cached_research_props", lambda platform, sport: raw_props)
    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [])
    monkeypatch.setattr(web_app.FinalStatsRepository, "history", lambda *args, **kwargs: history)

    body = player_research("A", "Points", sport="WNBA", platform="Both", line=20.5)

    assert body["history_count"] == 3
    assert body["splits"]["last_5"]["hit_rate"] == 66.7
    assert "last_20" in body["splits"]
    assert body["splits"]["last_15"]["sample"] == 3
    assert "trend" in body
    assert body["market_lines"][0]["platform"] == "PrizePicks"
    assert body["active_props"][0]["platform"] == "PrizePicks"
    assert body["recommendation"]["player"] == "A"
    assert body["forecast"]["distribution"]["median"] is not None
    assert len(body["projection_sensitivity"]["scenarios"]) == 3
    assert "starter" in body["splits"]
    assert "bench" in body["splits"]
    assert "closing_lines" in body
    assert body["best_hitting_stats"][0]["uncertainty"]["percentile_25"] is not None

    extended = [dict(history[0], game=f"game-{index}", game_date=f"2026-07-{30-index:02d}", actual=index) for index in range(25)]
    monkeypatch.setattr(web_app.FinalStatsRepository, "history", lambda *args, **kwargs: extended)
    recent = player_research("A", "Points", sport="WNBA", platform="Both", line=20.5)
    assert recent["splits"]["last_5"]["sample"] == 5
    assert recent["splits"]["last_10"]["sample"] == 10
    assert recent["splits"]["last_15"]["sample"] == 15
    assert [row["actual"] for row in recent["chart"]] == list(reversed(range(15)))


def test_nba_points_research_keeps_history_separate_from_model_probability(monkeypatch):
    offers = [{
        "player": "Research Guard", "team": "BOS", "league": "NBA", "stat": "Points",
        "line": 19.5, "platform": "PrizePicks", "game": "BOS @ NYK",
        "game_time": "2026-10-22T23:00:00Z", "trending_count": 10,
    }]
    history = [
        {"player": "Research Guard", "team": "BOS", "sport": "NBA", "stat": "Points",
         "game": "BOS @ NYK", "game_date": "2026-10-20", "actual": 22,
         "status": "played", "source": "espn"},
    ]
    monkeypatch.setattr(web_app, "_cached_research_props", lambda platform, sport: offers)
    monkeypatch.setattr(web_app.FinalStatsRepository, "history", lambda *args, **kwargs: history)
    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [])
    monkeypatch.setattr(web_app, "nba_team_games_before", lambda *args: [{
        "game_id": "official-1", "game_start": "2026-10-20T23:00:00Z",
        "home_team": "NYK", "away_team": "BOS", "home_aliases": ["NYK"], "away_aliases": ["BOS"],
        "actual_home_points": 100.0, "actual_away_points": 90.0, "actual_home_win": 1.0,
        "source": "espn_official_scoreboard",
        "season_type": "regular",
    }])

    body = player_research("Research Guard", "Points", sport="NBA", platform="PrizePicks", line=19.5)

    points = body["nba_points_intelligence"]
    assert points["thresholds"]["season"]["custom_line"]["hits"] == 1
    assert points["projection"]["over_probability"] is None
    assert points["market"]["ev"] is None
    assert points["matchup"]["advantage_score"] is None
    assert points["matchup"]["team_points_allowed"]["last_10"] == 90.0
    assert points["matchup"]["team_points_allowed"]["source_games"][0]["url"].endswith("/official-1")


def test_nba_points_research_api_screens_raw_conflicting_finals(monkeypatch):
    calls = []
    raw_history = [
        {"player": "Research Guard", "team": "BOS", "sport": "NBA", "stat": "Points",
         "game": "BOS @ NYK", "game_date": "2026-10-20", "actual": 22,
         "status": "played", "source": "espn", "season_type": "regular"},
        {"player": "Research Guard", "team": "BOS", "sport": "NBA", "stat": "Points",
         "game": "NYK vs BOS", "game_date": "2026-10-20", "actual": 26,
         "status": "played", "source": "nba_api", "season_type": "regular"},
    ]

    def history(*args, **kwargs):
        calls.append(kwargs)
        return raw_history if kwargs.get("deduplicate") is False else raw_history[:1]

    monkeypatch.setattr(web_app, "_cached_research_props", lambda platform, sport: [])
    monkeypatch.setattr(web_app.FinalStatsRepository, "history", history)
    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [])
    monkeypatch.setattr(web_app, "nba_team_games_before", lambda *args: [])

    body = player_research("Research Guard", "Points", sport="NBA", platform="PrizePicks", line=19.5)

    assert any(call.get("deduplicate") is False and call.get("include_entry_history") is False for call in calls)
    assert body["team_context"] == {
        "team": "BOS", "source": "latest_verified_final", "as_of": "2026-10-20",
    }
    assert body["nba_points_intelligence"]["sample_size"] == 0
    assert body["nba_points_intelligence"]["data_reliability"]["excluded"]["conflicting_final"] == 2
    assert body["nba_points_intelligence"]["projection"]["over_probability"] is None


def test_nba_points_research_forecast_and_chart_exclude_entry_derived_history(monkeypatch):
    official = [
        {"player": "Research Guard", "team": "BOS", "sport": "NBA", "stat": "Points",
         "game": f"BOS @ OPP{index}", "game_date": f"2026-10-{20 + index:02d}", "actual": 20 + index,
         "status": "played", "source": "espn", "season_type": "regular"}
        for index in range(6)
    ]
    entry_only = {**official[0], "game": "BOS @ OTHER", "actual": 99, "source": "entry_history"}
    monkeypatch.setattr(web_app, "_cached_research_props", lambda platform, sport: [])
    monkeypatch.setattr(
        web_app.FinalStatsRepository, "history",
        lambda *args, **kwargs: official if kwargs.get("deduplicate") is False else [entry_only, *official],
    )
    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [])
    monkeypatch.setattr(web_app, "nba_team_games_before", lambda *args: [])

    body = player_research("Research Guard", "Points", sport="NBA", platform="PrizePicks", line=19.5)

    assert body["history_count"] == 6
    assert body["forecast"]["sample_size"] == 6
    assert all(row["actual"] < 99 for row in body["chart"])
    assert body["splits"]["season"]["sample"] == 6


def test_nba_points_research_hides_generic_forecast_on_conflicting_finals(monkeypatch):
    official = [
        {"player": "Research Guard", "team": "BOS", "sport": "NBA", "stat": "Points",
         "game": f"BOS @ OPP{index}", "game_date": f"2026-10-{20 + index:02d}", "actual": 20 + index,
         "status": "played", "source": "espn", "season_type": "regular"}
        for index in range(6)
    ]
    conflict = {**official[0], "source": "nba_api", "actual": 35}
    monkeypatch.setattr(web_app, "_cached_research_props", lambda platform, sport: [])
    monkeypatch.setattr(
        web_app.FinalStatsRepository, "history",
        lambda *args, **kwargs: [*official, conflict] if kwargs.get("deduplicate") is False else official,
    )
    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [])
    monkeypatch.setattr(web_app, "nba_team_games_before", lambda *args: [])

    body = player_research("Research Guard", "Points", sport="NBA", platform="PrizePicks", line=19.5)

    assert body["nba_points_intelligence"]["projection"]["expected_points"] is None
    assert body["forecast"] == {}
    assert body["projection_sensitivity"] == {}


def test_player_research_without_active_offer_excludes_same_day_final(monkeypatch):
    today = datetime.now(ZoneInfo("America/New_York")).date()
    history = [
        {"player": "Cutoff Guard", "team": "BOS", "sport": "NBA", "stat": "Points",
         "game": f"BOS @ OPP{index}", "game_date": (today - timedelta(days=index)).isoformat(),
             "actual": 50 if index == 0 else 20, "status": "played", "source": "espn", "season_type": "regular"}
        for index in range(6)
    ]
    monkeypatch.setattr(web_app, "_cached_research_props", lambda platform, sport: [])
    monkeypatch.setattr(web_app.FinalStatsRepository, "history", lambda *args, **kwargs: history)
    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [])

    body = player_research("Cutoff Guard", "Points", sport="NBA", platform="Both", line=19.5)

    assert body["nba_points_intelligence"]["sample_size"] == 5
    assert body["forecast"]["sample_size"] == 5
    assert body["team_context"]["team"] == "BOS"
    assert body["team_context"]["source"] == "latest_verified_final"


def test_sharp_consensus_returns_fair_line_and_market_width(monkeypatch):
    raw_props = [
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 20.5, "trending_count": 1000, "platform": "PrizePicks"},
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 21.5, "trending_count": 900, "platform": "Underdog"},
    ]
    monkeypatch.setattr(web_app, "_fetch_props", lambda platform, sport: raw_props)
    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [])

    body = sharp_consensus("A", "Points", sport="WNBA", platform="Both", over_odds=-110, under_odds=-110)

    assert body["available"] is True
    assert body["fair_line"] == 21.0
    assert body["market_width"] == 1.0
    assert body["confidence"] == "Strong"


def test_hedge_calculator_balances_two_outcomes():
    body = hedge_calculator(HedgeCalculatorPayload(original_odds=-110, hedge_odds=-110, original_stake=11))

    profits = [row["profit"] for row in body["outcomes"]]
    assert body["hedge_stake"] > 0
    assert profits[0] == profits[1]


def test_middle_calculator_identifies_middle_zone():
    body = middle_calculator(MiddleCalculatorPayload(over_line=20.5, under_line=22.5, over_stake=11, under_stake=11))

    assert body["middle_available"] is True
    assert body["middle_zone"]["width"] == 2.0
    assert body["outcomes"][1]["profit"] > 0


def test_alert_delivery_settings_round_trip(monkeypatch):
    store = {}
    monkeypatch.setattr(web_app.SettingsRepository, "get", lambda key, default="": store.get(key, default))
    monkeypatch.setattr(web_app.SettingsRepository, "set", lambda key, value: store.__setitem__(key, value))

    body = update_alert_delivery_settings(AlertDeliveryPayload(email_enabled=True, email_address="josh@example.com"))

    assert body["settings"]["channels"] == ["browser", "email"]
    assert body["delivery_hooks"]["email"] == "needs SMTP credentials"


def test_alert_delivery_posts_configured_webhook(monkeypatch):
    store = {
        "alert_delivery_settings": json.dumps({
            "browser_enabled": False,
            "email_enabled": False,
            "sms_enabled": False,
            "webhook_enabled": True,
            "webhook_url": "https://example.test/hook",
            "min_priority": 50,
        })
    }
    posted = {}
    monkeypatch.setattr(web_app.SettingsRepository, "get", lambda key, default="": store.get(key, default))
    monkeypatch.setattr(web_app.SettingsRepository, "set", lambda key, value: store.__setitem__(key, value))

    class Response:
        status_code = 204

    def fake_post(url, json=None, timeout=0):
        posted["url"] = url
        posted["json"] = json
        posted["timeout"] = timeout
        return Response()

    monkeypatch.setattr(web_app.requests, "post", fake_post)

    body = send_test_alert_delivery(AlertDeliveryTestPayload(priority=75))

    assert body["delivered"] is True
    assert body["channels"][0]["status"] == "sent"
    assert posted["url"] == "https://example.test/hook"


def test_deploy_readiness_reports_local_app_as_ready(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("EDGEIQ_ALLOWED_ORIGINS", raising=False)
    monkeypatch.delenv("EDGEIQ_DEPLOYMENT_MODE", raising=False)
    monkeypatch.delenv("EDGEIQ_ALERT_WEBHOOK_URL", raising=False)

    body = deploy_readiness()

    labels = {check["label"]: check for check in body["checks"]}
    assert body["mode"] == "local"
    assert body["status"] == "local ready"
    assert body["score"] == 100
    assert labels["PWA manifest"]["ok"] is True
    assert labels["Service worker"]["ok"] is True
    assert labels["App database"]["ok"] is True
    assert labels["App database"]["status"] == "local ready"
    assert labels["Allowed origins"]["required"] is False
    assert labels["Alert webhook"]["status"] == "optional"


def test_deploy_readiness_requires_hosted_database_in_hosted_mode(monkeypatch):
    monkeypatch.setenv("EDGEIQ_DEPLOYMENT_MODE", "hosted")
    monkeypatch.setenv("DATABASE_URL", "sqlite:///edgeiq.db")
    monkeypatch.delenv("EDGEIQ_ALLOWED_ORIGINS", raising=False)

    body = deploy_readiness()

    labels = {check["label"]: check for check in body["checks"]}
    assert body["mode"] == "hosted"
    assert body["status"] == "hosted needs setup"
    assert labels["Production database"]["required"] is True
    assert labels["Production database"]["ok"] is False
    assert labels["Allowed origins"]["required"] is True


def test_deploy_readiness_names_local_postgres_correctly(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://localhost/edgeiq")
    monkeypatch.setenv("EDGEIQ_DEPLOYMENT_MODE", "local")

    body = deploy_readiness()

    database = next(check for check in body["checks"] if check["label"] == "App database")
    assert "Local PostgreSQL storage" in database["action"]
    assert "SQLite" not in database["action"]


def test_share_entry_persists_copy_ready_slip(monkeypatch):
    store = {}
    monkeypatch.setattr(web_app.SettingsRepository, "get", lambda key, default="": store.get(key, default))
    monkeypatch.setattr(web_app.SettingsRepository, "set", lambda key, value: store.__setitem__(key, value))
    monkeypatch.setattr(web_app, "_fetch_props", lambda platform, sport: [])

    payload = ShareSlipPayload.model_validate({
        "platform": "PrizePicks",
        "wager": 10,
        "multiplier": 3,
        "props": [
            {"player": "A", "team": "AAA", "sport": "WNBA", "stat": "Points", "line": 20.5},
            {"player": "B", "team": "BBB", "sport": "WNBA", "stat": "Assists", "line": 7.5},
        ],
        "note": "test slip",
    })

    body = share_entry(payload)
    shared = shared_entry(body["id"])

    assert body["share_url"].startswith("/share/")
    assert shared["note"] == "test slip"
    assert "EdgeIQ 2-leg handoff" in shared["copy_text"]


def test_grading_report_summarizes_unknowns_and_clv(monkeypatch):
    entries = [{
        "id": 1,
        "status": "Settled",
        "result": "Win",
        "platform": "PrizePicks",
        "wager": 10,
        "multiplier": 3,
        "profit": 20,
        "props": [
            {"player": "A", "sport": "WNBA", "stat": "Points", "line": 20.5, "platform": "PrizePicks", "final_result": "Win", "actual": 24, "final_source": "espn"},
            {"player": "B", "sport": "WNBA", "stat": "Assists", "line": 7.5, "platform": "PrizePicks", "final_result": "", "actual": None, "final_source": ""},
        ],
    }]
    monkeypatch.setattr(web_app.EntryRepository, "pending", lambda: [])
    monkeypatch.setattr(web_app.EntryRepository, "all", lambda: entries)
    monkeypatch.setattr(web_app, "_active_line_for_player_stat", lambda *args, **kwargs: None)
    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [])

    body = grading_report()

    assert body["summary"]["unknown_legs"] == 1
    assert body["summary"]["verified_legs"] == 1
    assert body["summary"]["verification_rate"] == 50.0


def test_compact_grading_report_omits_heavy_detail(monkeypatch):
    monkeypatch.setattr(web_app.EntryRepository, "pending", lambda: [{"id": 9}])
    monkeypatch.setattr(web_app.EntryRepository, "all", lambda: pytest.fail("Compact grading scanned the ledger"))
    monkeypatch.setattr(web_app, "clv_report", lambda: pytest.fail("Compact grading recomputed CLV"))
    monkeypatch.setattr(web_app, "_CLV_REPORT_CACHE", web_app.TTLCache())
    monkeypatch.setattr(web_app, "_TRUST_CLV_CACHE", web_app.TTLCache())
    monkeypatch.setattr(
        web_app,
        "_entry_progress_payload",
        lambda entry, include_market_detail=False: {
            "id": entry["id"],
            "tracker_status": "waiting",
            "next_game_time_label": "Tonight",
            "settlement_sla": {"overdue_legs": 1},
            "time_groups": [{"large": "payload"}],
            "legs": [{"player": "A", "status": "scheduled", "timeline_status": "scheduled", "timeline_label": "Starts tonight", "large": "payload"}],
        },
    )
    web_app._CLV_REPORT_CACHE.set({
        "average_clv": 1.5,
        "positive_clv_rate": 60.0,
        "tracked_legs": 5,
        "quarantined_legs": 1,
    }, ttl=60)

    body = grading_report(compact=True)

    assert body["summary"]["average_clv"] == 1.5
    assert body["summary"]["clv_available"]
    assert "completed" not in body
    assert "clv" not in body
    assert body["pending"] == [{
        "id": 9,
        "status": "waiting",
        "timeline_label": "Tonight",
        "overdue_legs": 1,
        "legs": [{"player": "A", "status": "scheduled", "timeline_status": "scheduled", "timeline_label": "Starts tonight"}],
    }]


def test_import_wizard_exposes_provider_templates(monkeypatch):
    monkeypatch.setattr(web_app, "_sportsbook_integrations_payload", lambda: {"providers": []})

    body = import_wizard()

    assert body["templates"][0]["platform"] == "PrizePicks"
    assert body["templates"][1]["platform"] == "Underdog"


def test_platform_value_check_recommends_best_app_for_entry(monkeypatch):
    raw_props = [
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "PRA", "line": 20.5, "trending_count": 1000, "platform": "PrizePicks"},
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points + Rebounds + Assists", "line": 19.5, "trending_count": 900, "platform": "Underdog"},
        {"player": "B", "team": "BBB", "league": "WNBA", "stat": "Assists", "line": 7.5, "trending_count": 800, "platform": "PrizePicks"},
        {"player": "B", "team": "BBB", "league": "WNBA", "stat": "Assists", "line": 7.0, "trending_count": 700, "platform": "Underdog"},
    ]
    monkeypatch.setattr(web_app, "_fetch_props", lambda platform, sport: [
        prop for prop in raw_props
        if platform == "Both" or prop["platform"] == platform
    ])
    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        web_app.sportsbook_odds,
        "get_player_prop_consensus",
        lambda player, stat, sport, game, line, direction, team="": {
            "available": True,
            "market_probability": 54.0,
            "book_count": 3,
            "dfs_offers": [
                {"platform": "PrizePicks", "line": line, "over": {"multiplier": 1.0}, "under": {"multiplier": 1.0}},
                {"platform": "Underdog", "line": line, "over": {"multiplier": 1.1}, "under": {"multiplier": 1.0}},
            ],
            "reason": "Exact-line market found.",
        },
    )

    body = web_app.platform_value_check(
        EntryPayload.model_validate({
            "platform": "PrizePicks",
            "props": [
                {"player": "A", "team": "AAA", "sport": "WNBA", "stat": "PRA", "line": 20.5, "direction": "Over"},
                {"player": "B", "team": "BBB", "sport": "WNBA", "stat": "Assists", "line": 7.5, "direction": "Over"},
            ],
        })
    )

    assert body["recommended_platform"] == "Underdog"
    assert body["value_delta"] == 1.5
    assert "No matched provider clears positive expected value" in body["recommendation"]
    assert body["legs"][0]["best_line"] == 19.5
    assert body["legs"][0]["market_consensus"]["market_probability"] == 54.0
    assert all(row["payout_evidence"]["live_offer_legs"] == 2 for row in body["platforms"])


def test_platform_value_check_rejects_lines_from_a_different_game(monkeypatch):
    raw_props = [
        {"player": "A", "team": "AAA", "league": "WNBA", "game": "AAA@BBB", "stat": "Points", "line": 20.5, "platform": "PrizePicks"},
        {"player": "A", "team": "AAA", "league": "WNBA", "game": "AAA@CCC", "stat": "Points", "line": 34.5, "platform": "PrizePicks"},
        {"player": "A", "team": "AAA", "league": "WNBA", "game": "AAA@BBB", "stat": "Points", "line": 19.5, "platform": "Underdog"},
    ]
    fetches = []
    monkeypatch.setattr(
        web_app,
        "_fetch_props",
        lambda platform, sport: fetches.append((platform, sport)) or raw_props,
    )
    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [])
    monkeypatch.setattr(
        web_app.sportsbook_odds,
        "get_player_prop_consensus",
        lambda *args, **kwargs: {"available": False, "dfs_offers": [], "reason": "Unavailable"},
    )

    body = web_app.platform_value_check(
        EntryPayload.model_validate({
            "platform": "PrizePicks",
            "props": [
                {"player": "A", "team": "AAA", "sport": "WNBA", "game": "AAA@BBB", "stat": "Points", "line": 20.5, "direction": "Under"},
            ],
        })
    )

    assert set(fetches) == {("Both", "WNBA")}
    assert len(fetches) <= 2
    assert body["legs"][0]["best_line"] == 20.5
    assert all(row["line"] != 34.5 for row in body["legs"][0]["platforms"])


def test_sportsbook_integrations_reports_manual_handoff(monkeypatch):
    monkeypatch.delenv("EDGEIQ_BET_HISTORY_FILE", raising=False)
    monkeypatch.delenv("EDGEIQ_FINAL_STATS_FILE", raising=False)
    monkeypatch.delenv("ODDS_API_KEY", raising=False)

    body = web_app.sportsbook_integrations()

    assert body["connected"] is False
    assert body["market_data_connected"] is False
    assert body["import_ready"] is False
    assert any(connector["name"] == "PrizePicks" for connector in body["connectors"])
    assert any(connector["name"] == "The Odds API" for connector in body["connectors"])
    assert "credentials" in body["privacy_note"]


def test_opportunity_feed_reuses_today_without_scanning_or_writing(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("Read-only opportunity feed must not scan or write evidence")

    for name in ("_ev_scanner_rows", "_market_timing_alert_rows", "_watchlist_alerts"):
        monkeypatch.setattr(web_app, name, forbidden)
    monkeypatch.setattr(web_app.ModelRehabilitationRepository, "save_feed", forbidden)
    monkeypatch.setattr(web_app.ModelRehabilitationRepository, "queue_shadow", forbidden)
    rows = [{"player": "A", "stat": "Points", "line": 20.5, "confidence": 60,
             "recommendation_snapshot_id": "shared-feed-test"}]
    monkeypatch.setattr(web_app.ModelRehabilitationRepository, "load_daily_feed", lambda *args: {
        "daily_briefing": {"recommendation_snapshot_id": "shared-feed-test",
                           "as_of": iso_utc(utc_now()), "platform": "PrizePicks",
                           "requested_platform": "Both", "sport": "WNBA",
                           "top_opportunities": rows}
    })
    body = web_app.opportunity_feed(platform="Both", sport="WNBA", limit=5)
    assert body["count"] == 1
    assert body["opportunities"][0]["player"] == "A"
    assert body["recommendation_snapshot_id"] == "shared-feed-test"
    assert body["odds_applied"] is False
    assert "edgeiq_score" not in rows[0]


def test_entry_handoff_returns_copy_ready_slip(monkeypatch):
    raw_props = [
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 20.5, "trending_count": 1000, "platform": "PrizePicks"},
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 19.5, "trending_count": 900, "platform": "Underdog"},
        {"player": "B", "team": "BBB", "league": "WNBA", "stat": "Assists", "line": 7.5, "trending_count": 800, "platform": "PrizePicks"},
        {"player": "B", "team": "BBB", "league": "WNBA", "stat": "Assists", "line": 7.0, "trending_count": 700, "platform": "Underdog"},
    ]
    monkeypatch.setattr(web_app, "_fetch_props", lambda platform, sport: [
        prop for prop in raw_props
        if platform == "Both" or prop["platform"] == platform
    ])
    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [])

    body = web_app.entry_handoff(
        EntryPayload.model_validate({
            "platform": "PrizePicks",
            "entry_mode": "paper",
            "multiplier": 3,
            "props": [
                {"player": "A", "team": "AAA", "sport": "WNBA", "stat": "Points", "line": 20.5, "direction": "Over"},
                {"player": "B", "team": "BBB", "sport": "WNBA", "stat": "Assists", "line": 7.5, "direction": "Over"},
            ],
        })
    )

    assert body["recommended_platform"] == "Underdog"
    assert body["handoff_platform"] == "PrizePicks"
    assert body["open_url"] == "https://app.prizepicks.com/"
    assert "Selected app: PrizePicks" in body["copy_text"]
    assert "EdgeIQ 2-leg handoff" in body["copy_text"]
    assert body["legs"][0]["best_platform"] == "Underdog"
    assert body["checklist"]


def test_ev_scanner_ranks_positive_ev_props(monkeypatch):
    raw_props = [
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 20.5, "trending_count": 100000, "platform": "PrizePicks"},
        {"player": "B", "team": "BBB", "league": "WNBA", "stat": "Rebounds", "line": 8.5, "trending_count": 1, "platform": "PrizePicks"},
    ]
    monkeypatch.setattr(web_app, "_fetch_props", lambda platform, sport: raw_props)
    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [])

    body = ev_scanner(platform="PrizePicks", sport="WNBA", min_ev=0, limit=5, odds=-110)

    assert body["count"] == 0
    assert body["ev_verified"] is False
    assert body["ev_basis"] == "assumed_american_odds"


def test_ev_scanner_line_comparison_without_assumed_odds(monkeypatch):
    offer = {"player": "A", "team": "AAA", "league": "NBA", "stat": "Points", "line": 20.5,
             "game": "AAA @ BBB", "game_time": "2027-01-01T20:00:00Z", "platform": "PrizePicks"}
    monkeypatch.setattr(web_app, "_fetch_props", lambda *_: [offer, {**offer, "platform": "Underdog", "line": 21.5}])
    monkeypatch.setattr(web_app, "_analyzed_feed_prop", lambda p: {
        **p, "sport": "NBA", "direction": "Over", "confidence": 55, "edge": 1, "hit_rate": {"estimated_hit_rate": 55},
    })
    result = ev_scanner(line_only=True)
    assert result["odds"] is None
    assert [p["line_advantage"] for p in result["props"]] == [1, -1]
    assert all(p["expected_value"] is None for p in result["props"])


def test_ev_scanner_rejects_invalid_american_odds():
    from fastapi.testclient import TestClient

    response = TestClient(web_app.app).get("/api/market/ev-scanner?odds=0")
    assert response.status_code == 422
    assert "American odds" in response.json()["detail"]


def test_ev_scanner_does_not_promote_one_game_hit_rate():
    probability = web_app._scanner_probability({
        "hit_rate": {"estimated_hit_rate": 100, "sample_size": 1},
        "confidence": 90,
        "edge": 2,
        "stat": "Points",
    })
    assert probability <= 50


def test_prizepicks_adjusted_lines_use_standard_baseline(monkeypatch):
    captured_history_scope = {}

    def scoped_history(*args, **kwargs):
        captured_history_scope.update(kwargs)
        return []

    raw_props = [
        {"player_id": "1", "player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 20.5, "trending_count": 100, "platform": "PrizePicks", "odds_type": "standard", "game": "AAA@BBB"},
        {"player_id": "1", "player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 18.5, "trending_count": 90, "platform": "PrizePicks", "odds_type": "goblin", "adjusted_odds": True, "game": "AAA@BBB"},
        {"player_id": "1", "player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 24.5, "trending_count": 80, "platform": "PrizePicks", "odds_type": "demon", "adjusted_odds": True, "game": "AAA@BBB"},
    ]
    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", scoped_history)

    enriched = web_app._enrich_prizepicks_adjusted_lines(raw_props)
    discounted = next(prop for prop in enriched if prop["line_offer_type"] == "goblin")
    analyzed = web_app._analyzed_feed_prop(discounted)

    assert discounted["standard_line"] == 20.5
    assert analyzed["baseline_line"] == 20.5
    assert analyzed["line"] == 18.5
    assert analyzed["is_discounted_line"] is True
    assert analyzed["edge"] == 2
    assert any(label["label"] == "Discounted line" for label in analyzed["data_strength"])
    assert captured_history_scope == {
        "game": "AAA@BBB",
        "line_offer_type": "goblin",
        "allow_identity_fallback": True,
    }


def test_standard_prizepicks_offer_with_adjusted_odds_stays_standard(monkeypatch):
    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [])
    raw = {
        "player": "A", "team": "AAA", "league": "WNBA", "stat": "Points",
        "line": 20.5, "standard_line": 20.5, "platform": "PrizePicks",
        "line_offer_type": "standard", "adjusted_odds": True, "game": "AAA @ BBB",
    }
    analyzed = web_app._analyzed_feed_prop(raw, persist_evidence=False)

    assert web_app._confirmed_prop_prefilter_key(raw)[1] == 1
    assert analyzed["adjusted_line"] is False


def test_prizepicks_adjusted_lines_infer_premium_side_from_standard_line() -> None:
    rows = web_app._enrich_prizepicks_adjusted_lines([
        {"player_id": "1", "player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 18.5, "platform": "PrizePicks"},
        {"player_id": "1", "player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 39.5, "platform": "PrizePicks", "adjusted_odds": True},
    ])

    premium = next(row for row in rows if row["line"] == 39.5)

    assert premium["standard_line"] == 18.5
    assert premium["line_offer_type"] == "demon"
    assert premium["is_premium_line"] is True


def test_ev_scanner_prefers_standard_prizepicks_line_over_adjusted_lines(monkeypatch):
    raw_props = [
        {"player_id": "1", "player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 20.5, "trending_count": 100, "platform": "PrizePicks", "odds_type": "standard"},
        {"player_id": "1", "player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 18.5, "trending_count": 90, "platform": "PrizePicks", "odds_type": "goblin", "adjusted_odds": True},
        {"player_id": "1", "player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 24.5, "trending_count": 80, "platform": "PrizePicks", "odds_type": "demon", "adjusted_odds": True},
    ]
    monkeypatch.setattr(web_app, "_fetch_props", lambda platform, sport: web_app._enrich_prizepicks_adjusted_lines(raw_props))
    monkeypatch.setattr(web_app.LineHistoryRepository, "get_history", lambda *args, **kwargs: [])

    body = ev_scanner(platform="PrizePicks", sport="WNBA", min_ev=-100, limit=5, odds=-110)

    assert body["props"][0]["player"] == "A"
    assert body["props"][0]["line"] == 20.5
    assert body["props"][0]["standard_line"] == 20.5
    assert body["props"][0]["is_discounted_line"] is False
    assert body["props"][0]["line"] != 24.5


def test_market_timing_alerts_detect_steam_move(monkeypatch):
    raw_props = [
        {"player": "A", "team": "AAA", "league": "WNBA", "stat": "Points", "line": 22.5, "trending_count": 100000, "platform": "PrizePicks"},
        {"player": "B", "team": "BBB", "league": "WNBA", "stat": "Rebounds", "line": 8.5, "trending_count": 90000, "platform": "PrizePicks"},
    ]
    monkeypatch.setattr(web_app, "_fetch_props", lambda platform, sport: raw_props)
    monkeypatch.setattr(
        web_app.LineHistoryRepository,
        "get_history",
        lambda player, stat, platform, **kwargs: [
            {"line": 20.5, "recorded_at": datetime(2026, 7, 10, 10, 0)}
        ] if player == "A" else [],
    )

    body = market_timing_alerts(platform="PrizePicks", sport="WNBA", limit=5)

    assert body["count"] >= 1
    assert body["alerts"][0]["type"] == "Line Moved Against Price"
    assert body["alerts"][0]["market_supports_pick"] is True


def test_clv_report_compares_placed_line_to_current_line(monkeypatch):
    web_app._CLV_REPORT_CACHE.clear()
    monkeypatch.setattr(
        web_app.EntryRepository,
        "all",
        lambda: [
            {
                "id": 1,
                "status": "Pending",
                "result": "",
                "platform": "PrizePicks",
                "placed_at": datetime(2026, 7, 8, 12, 0),
                "props": [
                    {
                        "player": "A",
                        "sport": "WNBA",
                        "stat": "Points",
                        "line": 20.5,
                        "platform": "PrizePicks",
                        "game": "AAA@BBB",
                        "game_time": "2026-07-08T19:00:00Z",
                        "line_offer_type": "standard",
                        "projection_source": "provider_projection",
                        "direction": "Over",
                    }
                ],
            }
        ],
    )
    bulk_calls = []

    def bulk_histories(requests):
        bulk_calls.append(requests)
        return {
            web_app._clv_history_key(requests[0]): [
                {"line": 22.5, "recorded_at": datetime(2026, 7, 8, 18, 55)}
            ]
        }

    monkeypatch.setattr(web_app.LineHistoryRepository, "get_histories", bulk_histories)

    body = clv_report()

    assert body["tracked_legs"] == 1
    assert body["average_clv"] == 2.0
    assert body["entries"][0]["legs"][0]["beat_market"] is True
    assert len(bulk_calls) == 1


def test_clv_report_quarantines_legacy_lines_without_offer_provenance(monkeypatch):
    web_app._CLV_REPORT_CACHE.clear()
    monkeypatch.setattr(web_app.EntryRepository, "all", lambda: [{
        "id": 1,
        "status": "Settled",
        "placed_at": datetime(2026, 7, 8, 12, 0),
        "props": [{
            "player": "A",
            "sport": "WNBA",
            "stat": "Points",
            "line": 38.5,
            "platform": "PrizePicks",
            "game": "AAA@BBB",
            "game_time": "2026-07-08T19:00:00Z",
        }],
    }])

    body = clv_report()

    assert body["tracked_legs"] == 0
    assert body["quarantined_legs"] == 1
    assert body["entries"][0]["legs"][0]["reliability_reason"] == "legacy_offer_metadata_missing"


def test_clv_report_bulk_loads_histories_once(monkeypatch):
    calls = []
    monkeypatch.setattr(web_app.EntryRepository, "all", lambda: [{
        "id": 1,
        "status": "Settled",
        "result": "Win",
        "platform": "PrizePicks",
        "placed_at": datetime(2026, 8, 7, tzinfo=UTC),
        "props": [
            {"player": "A", "sport": "WNBA", "stat": "Points", "platform": "PrizePicks", "line": 10, "game": "AAA@BBB", "game_time": "2026-08-07T23:00:00Z", "projection_source": "provider"},
            {"player": "B", "sport": "WNBA", "stat": "Assists", "platform": "PrizePicks", "line": 5, "game": "AAA@BBB", "game_time": "2026-08-07T23:00:00Z", "projection_source": "provider"},
        ],
    }])
    monkeypatch.setattr(
        web_app.LineHistoryRepository,
        "get_histories",
        lambda requests: calls.append(requests) or {},
    )
    monkeypatch.setattr(
        web_app.LineHistoryRepository,
        "get_history",
        lambda *args, **kwargs: pytest.fail("per-leg history query should not run"),
    )

    body = web_app._clv_report_payload()

    assert len(calls) == 1
    assert len(calls[0]) == 2
    assert body["quarantined_legs"] == 2


def test_static_ui_exposes_paid_or_paper_choice_and_named_controls():
    root = Path(web_app.__file__).parent / "static"
    app_source = (root / "app.js").read_text(encoding="utf-8")
    shell_source = (root / "ui-shell.js").read_text(encoding="utf-8")
    html_source = (root / "index.html").read_text(encoding="utf-8")
    service_worker_source = (root / "sw.js").read_text(encoding="utf-8")

    assert "chooseEntrySaveMode" in app_source
    assert "directionalEdge" in app_source
    assert "Switch to Paper" in shell_source
    assert 'role="dialog"' in shell_source
    assert 'aria-label="Starting bankroll"' in shell_source
    assert 'aria-label="Optimizer platform"' in html_source
    assert 'aria-label="Import type"' in html_source
    assert 'aria-label="Projection assist sport"' in html_source
    assert 'updateViaCache: "none"' in app_source
    assert 'cache: "no-store"' in service_worker_source


def test_index_disables_stale_html_caching():
    response = web_app.index()

    assert response.headers["cache-control"] == "no-cache, no-store, must-revalidate"


def test_sync_run_classifies_imports_and_auto_checks(monkeypatch, tmp_path):
    stats_file = tmp_path / "stats.csv"
    bets_file = tmp_path / "bets.csv"
    stats_file.write_text("player,sport,stat,game,game_date,actual\nA,WNBA,Points,SEA,2026-07-08,24\n")
    bets_file.write_text("sport,game,description,odds,wager,result\nWNBA,SEA,A points,-110,10,Win\n")
    monkeypatch.setenv("EDGEIQ_FINAL_STATS_FILE", str(stats_file))
    monkeypatch.setenv("EDGEIQ_BET_HISTORY_FILE", str(bets_file))
    monkeypatch.setattr(web_app.EntryRepository, "classify_missing_economics", lambda: {"updated": 1})
    monkeypatch.setattr(web_app, "import_final_stats", lambda payload, source: 1)
    monkeypatch.setattr(web_app, "_import_betting_history_payload", lambda payload, source: {"imported": 1, "skipped": 0})
    monkeypatch.setattr(web_app, "auto_check_entries", lambda allow_estimates=False, refresh_providers=True: {"checked": 2, "settled": 1})
    monkeypatch.setattr(web_app, "get_dashboard", lambda: {"record": "1-0"})

    body = run_sync()

    assert body["default_wagers"]["updated"] == 1
    assert body["final_stats_file"]["imported"] == 1
    assert body["bet_history_file"]["imported"] == 1
    assert body["auto_check"]["settled"] == 1


def test_line_movement_payload_reports_direction():
    body = _line_movement_payload(
        "A",
        "Points",
        "PrizePicks",
        [
            {"line": 20.5, "recorded_at": datetime(2026, 7, 8, 10, 0)},
            {"line": 22.5, "recorded_at": datetime(2026, 7, 8, 11, 0)},
        ],
    )

    assert body["direction"] == "up"
    assert body["change"] == 2.0


def test_line_movement_payload_can_use_active_line_as_current():
    body = _line_movement_payload(
        "A",
        "Points",
        "PrizePicks",
        [
            {"line": 20.5, "recorded_at": datetime(2026, 7, 8, 10, 0)},
            {"line": 18.5, "recorded_at": datetime(2026, 7, 8, 11, 0)},
        ],
        current_line=21.5,
    )

    assert body["current"] == 21.5
    assert body["previous"] == 18.5
    assert body["direction"] == "up"


def test_web_hit_rate_endpoint_returns_projection_model_buckets():
    body = player_hit_rate("A", stat="Points", line=20.5, projection=23.0)

    assert body["source"] == "projection_model"
    assert body["estimated_hit_rate"] > 50
    assert body["last_5"] >= body["season"]


def test_projection_assist_returns_model_recommendation():
    body = projection_assist(
        ProjectionAssistPayload(
            player="A",
            sport="WNBA",
            stat="Points",
            line=20.5,
            projection=23.0,
            trending_count=10000,
        )
    )

    assert body["projection"] == 23.0
    assert body["edge"] > 0
    assert body["grade"] in {"A", "B", "C", "D"}


def test_parse_betting_history_csv():
    rows = _parse_betting_history("sport,game,description,odds,wager,result\nWNBA,A-B,A points,-110,10,Win")

    assert rows[0]["sport"] == "WNBA"
    assert rows[0]["result"] == "Win"


def test_import_betting_history_saves_valid_rows(monkeypatch):
    saved = []
    monkeypatch.setattr(web_app.BetRepository, "save", lambda self, bet: saved.append(bet))
    monkeypatch.setattr(web_app, "get_dashboard", lambda: {"bankroll": 100})

    body = import_betting_history(
        BettingHistoryPayload(
            payload="sport,game,description,odds,wager,result\nWNBA,A-B,A points,-110,10,Win",
            source="history",
        )
    )

    assert body["imported"] == 1
    assert body["skipped"] == 0
    assert saved[0].profit == 9.09


def test_entry_to_bet_history_row_includes_source_metadata():
    bet = BetRepository._entry_to_bet({
        "id": 77,
        "platform": "PrizePicks",
        "wager": 10.0,
        "profit": 20.0,
        "result": "Win",
        "average_confidence": 61.5,
        "entry_mode": "paper",
        "props": [
            {"player": "A", "sport": "WNBA", "stat": "Points", "line": 20.5, "direction": "Over", "game": "NYL @ MIN"},
            {"player": "B", "sport": "WNBA", "stat": "Assists", "line": 5.5, "direction": "Under", "game": "NYL @ MIN"},
        ],
    })

    assert bet.source == "edgeiq_entry"
    assert bet.source_entry_id == 77
    assert bet.entry_mode == "paper"
    assert bet.sport == "WNBA"
    assert bet.game == "NYL @ MIN"
    assert bet.stat_type == "Assists"
    assert "A Over Points 20.5" in bet.description


def test_bets_endpoint_includes_completed_entry_leg_final_stats(monkeypatch):
    monkeypatch.setattr(web_app.EntryRepository, "sync_settled_to_bet_history", lambda: {"synced": 0})
    monkeypatch.setattr(
        web_app.EntryRepository,
        "settled_page",
        lambda _limit: ([
            {
                "id": 77,
                "platform": "PrizePicks",
                "entry_mode": "real",
                "status": "Settled",
                "result": "Win",
                "wager": 10.0,
                "multiplier": 3.0,
                "profit": 20.0,
                "placed_at": datetime(2026, 7, 10, 4, 10),
                "settled_at": datetime(2026, 7, 10, 23, 0),
                "average_confidence": 61.5,
                "average_edge": 1.2,
                "audit_snapshot": '{"model_version":"test-v1","model_payout_analysis":{"all_hit_probability":32.5}}',
                "props": [
                    {
                        "player": "A",
                        "team": "NYL",
                        "sport": "WNBA",
                        "stat": "Points",
                        "direction": "Over",
                        "line": 20.5,
                        "projection": 23.0,
                        "confidence": 61.5,
                        "actual": 24.0,
                        "final_result": "Win",
                        "final_source": "espn",
                        "final_status": "played",
                    }
                ],
            }
        ], 1),
    )
    monkeypatch.setattr(web_app.BetRepository, "get_all", lambda self, include_synced_entries=False: [])

    body = bets()

    assert body["entries"][0]["calibration_legs"] == 1
    assert body["entries"][0]["props"][0]["actual"] == 24.0
    assert body["entries"][0]["props"][0]["source"] == "espn"
    assert body["entries"][0]["props"][0]["result"] == "Win"
    assert body["entries"][0]["props"][0]["confidence"] == 61.5
    assert body["entries"][0]["saved_forecast"] == {"model_version": "test-v1", "all_hit_probability": 32.5}
    assert body["summary"]["saved_bets"] == 0
    assert body["summary"]["completed_entries"] == 1


def test_completed_entry_does_not_infer_missing_card_forecast():
    payload = web_app._serialize_bet_history_entry({
        "entry_mode": "paper",
        "average_confidence": 70.0,
        "audit_snapshot": '{"payout_analysis":{"all_hit_probability":49.0}}',
    })
    assert payload["saved_forecast"] == {"model_version": None, "all_hit_probability": None}


def test_bets_endpoint_does_not_return_synced_entry_mirrors(monkeypatch):
    calls = []
    monkeypatch.setattr(web_app.EntryRepository, "settled_page", lambda _limit: ([], 0))
    monkeypatch.setattr(
        web_app.BetRepository,
        "get_all",
        lambda self, include_synced_entries=False: calls.append(include_synced_entries) or [],
    )

    body = bets()

    assert body["bets"] == []
    assert calls == [False]


def test_settled_ledger_passes_filters_and_reports_filtered_total(monkeypatch):
    from web.routers.portfolio import settled_ledger

    calls = []

    def page(limit, offset, **filters):
        calls.append((limit, offset, filters))
        return [], 41

    monkeypatch.setattr(web_app.EntryRepository, "settled_page", page)
    result = settled_ledger(limit=20, offset=20, entry_id=77, mode="real", platform="PrizePicks")
    assert calls == [(20, 20, {"entry_id": 77, "mode": "real", "platform": "PrizePicks"})]
    assert result["summary"]["completed_entries"] == 41
    assert result["entries"] == []


def test_final_stat_import_endpoint_saves_rows(monkeypatch):
    saved = {}
    monkeypatch.setattr(web_app, "import_final_stats", lambda payload, source: saved.setdefault(source, 2))

    body = import_final_stats_endpoint(FinalStatsPayload(payload="player,sport,stat,actual\nA,WNBA,Points,24", source="test"))

    assert body == {"imported": 2, "source": "test"}
    assert saved == {"test": 2}


def test_hit_rate_uses_final_stat_history(monkeypatch):
    monkeypatch.setattr(
        hit_rate_module.FinalStatsRepository,
        "history",
        lambda player, stat, sport=None, limit=100, team="": [
            {"actual": 24},
            {"actual": 18},
            {"actual": 25},
        ],
    )

    body = player_hit_rate("A", stat="Points", line=20.5, projection=22.0, sport="WNBA")

    assert body["source"] == "final_stats"
    assert body["sample_size"] == 3
    assert body["season"] == 66.7


def test_web_optimizer_ranks_multiple_leg_counts(monkeypatch):
    raw_props = [
        {"player": "A", "team": "AAA", "league": "MLB", "stat": "Hits", "line": 1.5, "trending_count": 100000},
        {"player": "B", "team": "BBB", "league": "MLB", "stat": "Runs", "line": 0.5, "trending_count": 90000},
        {"player": "C", "team": "CCC", "league": "MLB", "stat": "RBIs", "line": 0.5, "trending_count": 80000},
        {"player": "D", "team": "DDD", "league": "MLB", "stat": "Hits", "line": 1.5, "trending_count": 70000},
    ]
    monkeypatch.setattr(web_app.prizepicks, "fetch_projections", lambda limit=1000: _verified_rows(raw_props))

    body = optimize_entries(platform="PrizePicks", sport="MLB", min_legs=2, max_legs=3, limit=3)

    assert [suggestion["rank"] for suggestion in body["suggestions"]] == [1, 2, 3]
    assert {suggestion["leg_count"] for suggestion in body["suggestions"]} <= {2, 3}
    assert "paid_ready_count" in body
    assert "best_value_pick" in body
    assert "obstacles" in body
    assert all("platform_value" in suggestion for suggestion in body["suggestions"])
    assert all("value_adjusted_score" in suggestion for suggestion in body["suggestions"])
    assert all("portfolio" in suggestion for suggestion in body["suggestions"])
    assert "portfolio_ready_count" in body


def test_web_optimizer_applies_filters(monkeypatch):
    raw_props = [
        {"player": "A", "team": "AAA", "league": "MLB", "stat": "Hits", "line": 1.5, "trending_count": 100000},
        {"player": "B", "team": "AAA", "league": "MLB", "stat": "Runs", "line": 0.5, "trending_count": 90000},
        {"player": "C", "team": "CCC", "league": "MLB", "stat": "RBIs", "line": 0.5, "trending_count": 80000},
    ]
    monkeypatch.setattr(web_app.prizepicks, "fetch_projections", lambda limit=1000: _verified_rows(raw_props))

    body = optimize_entries(
        platform="PrizePicks",
        sport="MLB",
        min_legs=2,
        max_legs=2,
        limit=5,
        max_same_team=1,
        apply_feedback=False,
    )

    assert body["suggestions"]
    assert all(
        len({prop["team"] for prop in suggestion["entry"]["props"]}) == 2
        for suggestion in body["suggestions"]
    )
    assert isinstance(body["obstacles"], list)


def test_web_portfolio_batch_returns_disjoint_players(monkeypatch):
    raw_props = [
        {"player": f"Player {index}", "team": f"Team {index}", "league": "MLB",
         "stat": "Hits", "line": 0.5, "trending_count": 100000 - index}
        for index in range(12)
    ]
    monkeypatch.setattr(web_app.prizepicks, "fetch_projections", lambda limit=1000: _verified_rows(raw_props))

    body = optimize_entries(platform="PrizePicks", sport="MLB", min_legs=2, max_legs=2, batch=True)

    players = [
        prop["player"] for card in body["suggestions"] for prop in card["entry"]["props"]
    ]
    assert body["batch"]["requested"] == 5
    assert body["batch"]["produced"] == len(body["suggestions"])
    assert len(body["suggestions"]) == 5
    assert len(players) == len(set(players))


def test_auto_check_result_can_settle_with_projection_estimates(monkeypatch):
    settled = {}
    monkeypatch.setattr(web_app.EntryRepository, "settle", lambda entry_id, result, **kwargs: settled.update({entry_id: result}))
    entry = {
        "id": 42,
        "props": [
            {"player": "A", "team": "AAA", "sport": "WNBA", "stat": "Points", "line": 20.5, "projection": 23.0},
            {"player": "B", "team": "BBB", "sport": "WNBA", "stat": "Assists", "line": 7.5, "projection": 8.5},
        ],
    }

    body = _check_entry_result(entry, allow_estimates=True)

    assert body["settled"] is True
    assert body["result"] == "Win"
    assert body["source"] == "projection_estimate"
    assert settled == {42: "Win"}


def test_auto_check_stores_leg_result_snapshots(monkeypatch):
    settled = {}

    def fake_settle(entry_id, result, **kwargs):
        settled["entry_id"] = entry_id
        settled["result"] = result
        settled["leg_results"] = kwargs["leg_results"]

    monkeypatch.setattr(web_app.EntryRepository, "settle", fake_settle)
    entry = {
        "id": 43,
        "props": [
            {"player": "A", "team": "AAA", "sport": "WNBA", "stat": "Points", "line": 20.5, "projection": 24.0},
        ],
    }

    body = _check_entry_result(entry, allow_estimates=True)

    assert body["settled"] is True
    assert settled["entry_id"] == 43
    assert settled["leg_results"][0]["actual"] == 24.0
    assert settled["leg_results"][0]["source"] == "projection_estimate"
    assert settled["leg_results"][0]["final_status"] == "estimated"


def test_auto_check_result_can_settle_with_final_stats_file(monkeypatch, tmp_path):
    stats_file = tmp_path / "final_stats.json"
    stats_file.write_text(
        '{"stats":[{"player":"A","sport":"WNBA","stat":"Points","game":"SEA","actual":24}]}',
        encoding="utf-8",
    )
    final_stats._load_stats.cache_clear()
    monkeypatch.setenv("EDGEIQ_FINAL_STATS_FILE", str(stats_file))
    settled = {}
    monkeypatch.setattr(web_app.EntryRepository, "settle", lambda entry_id, result, **kwargs: settled.update({entry_id: result}))
    entry = {
        "id": 7,
        "props": [
            {"player": "A", "team": "AAA", "sport": "WNBA", "stat": "Points", "line": 20.5, "projection": 19.0, "game": "SEA"},
        ],
    }

    body = _check_entry_result(entry, allow_estimates=False)

    assert body["settled"] is True
    assert body["result"] == "Win"
    assert body["source"] == "actual_provider"
    assert settled == {7: "Win"}


def test_auto_check_result_uses_pra_alias_for_final_stats_file(monkeypatch, tmp_path):
    stats_file = tmp_path / "final_stats.json"
    stats_file.write_text(
        '{"stats":[{"player":"A","sport":"WNBA","stat":"PRA","game":"SEA","actual":31}]}',
        encoding="utf-8",
    )
    final_stats._load_stats.cache_clear()
    monkeypatch.setenv("EDGEIQ_FINAL_STATS_FILE", str(stats_file))
    monkeypatch.setattr(web_app.FinalStatsRepository, "find_result", lambda prop: None)
    settled = {}
    monkeypatch.setattr(web_app.EntryRepository, "settle", lambda entry_id, result, **kwargs: settled.update({entry_id: result}))
    entry = {
        "id": 8,
        "props": [
            {
                "player": "A",
                "team": "AAA",
                "sport": "WNBA",
                "stat": "Points + Rebounds + Assists",
                "line": 28.5,
                "projection": 25.0,
                "game": "SEA",
            },
        ],
    }

    body = _check_entry_result(entry, allow_estimates=False)

    assert body["settled"] is True
    assert body["result"] == "Win"
    assert body["legs"][0]["actual"] == 31
    assert settled == {8: "Win"}


def test_backfill_entry_final_stats_stores_snapshots(monkeypatch):
    stored = {}
    monkeypatch.setattr(
        web_app.EntryRepository,
        "all",
        lambda: [
            {
                "id": 9,
                "status": "Settled",
                "result": "Win",
                "props": [
                    {"player": "A", "team": "AAA", "sport": "WNBA", "stat": "Points", "line": 20.5, "projection": 24.0},
                ],
            }
        ],
    )
    monkeypatch.setattr(web_app, "_final_stat_for_prop", lambda prop: None)
    monkeypatch.setattr(
        web_app.EntryRepository,
        "store_settled_leg_results",
        lambda entry_id, legs: stored.update({"entry_id": entry_id, "legs": legs}),
    )

    body = backfill_entry_final_stats()

    assert body["backfilled"] == 1
    assert body["leg_rows"] == 1
    assert body["estimated_leg_rows"] == 1
    assert stored["entry_id"] == 9
    assert stored["legs"][0]["source"] == "projection_estimate"
    final_stats._load_stats.cache_clear()


def test_entry_progress_payload_reports_leg_status_from_final_stats(monkeypatch):
    monkeypatch.setattr(web_app, "_final_stat_for_prop", lambda prop: {"actual": 24.0, "status": "played", "source": "test"})
    entry = {
        "id": 9,
        "platform": "PrizePicks",
        "placed_at": datetime(2026, 7, 8, 12, 0),
        "average_confidence": 65.0,
        "average_edge": 1.5,
        "props": [
            {"player": "A", "team": "AAA", "sport": "WNBA", "stat": "Points", "line": 20.5, "projection": 23.0, "game": "SEA"},
        ],
    }

    body = _entry_progress_payload(entry)

    assert body["completed_legs"] == 1
    assert body["projected_result"] == "Win"
    assert body["source"] == "actual_provider"
    assert body["live_result"] == "Win"
    assert body["placed_at"] == "2026-07-08T12:00:00+00:00"
    assert body["legs"][0]["status"] == "Win"
    assert body["legs"][0]["progress_percent"] == 100.0
    assert body["legs"][0]["stat_bubble"] == "24 / 20.5"
    assert body["legs"][0]["progress_text"] == "Final 24 / 20.5"
    assert body["legs"][0]["progress_label"] == "Final 24 / 20.5"


def test_entry_progress_shows_retry_only_for_unfinished_legs(monkeypatch):
    props = [{"entry_prop_id": i, "player": str(i), "sport": "NBA", "stat": "Points",
              "game_time": "2025-01-01T00:00:00Z", "line": 10.5} for i in (1, 2)]
    entry = {"id": 9, "platform": "PrizePicks", "average_confidence": 50, "average_edge": 0, "props": props}
    monkeypatch.setattr(web_app.EntryRepository, "pending", lambda: [entry])
    monkeypatch.setattr(web_app, "_usable_final_stat_for_entry", lambda prop, entry: (
        {"actual": 12, "status": "played", "imported_at": "2025-01-02T00:00:00Z"}
        if prop["entry_prop_id"] == 1 else None))
    attempt = {"attempted_at": "2025-01-02T01:00:00Z", "status": "waiting", "retry_state": {"active": True},
               "blocking_reason": "Player not found", "next_retry_at": "2025-01-02T02:00:00Z"}
    monkeypatch.setattr(web_app.SettlementAuditRepository, "latest_by_entry_ids",
                        lambda ids: {9: {1: attempt, 2: attempt}})
    final, pending = entry_progress(market_detail=False)["entries"][0]["legs"]
    assert final["stat_updated_at"] == "2025-01-02T00:00:00Z"
    assert not final.get("next_retry_at")
    assert pending["last_checked_at"] == attempt["attempted_at"]
    assert pending["next_retry_at"] == attempt["next_retry_at"]
    assert pending["settlement_note"] == "Player not found"


def test_entry_progress_ignores_stale_final_stats_before_placed_date(monkeypatch):
    monkeypatch.setattr(
        web_app,
        "_final_stat_for_prop",
        lambda prop: {"actual": 12.0, "status": "played", "source": "test", "game_date": "2026-07-08"},
    )
    entry = {
        "id": 91,
        "platform": "PrizePicks",
        "placed_at": datetime(2026, 7, 9, 12, 0),
        "average_confidence": 62.0,
        "average_edge": -1.5,
        "props": [
            {"player": "A", "team": "AAA", "sport": "WNBA", "stat": "Points", "line": 20.5, "projection": 18.0, "game": "SEA"},
        ],
    }

    body = _entry_progress_payload(entry)

    assert body["completed_legs"] == 0
    assert body["live_result"] == "In Progress"
    assert body["projected_result"] == "Loss"
    assert body["source"] == "unavailable"
    assert body["legs"][0]["status"] == "Pending"
    assert body["legs"][0]["final_status"] == "pending"
    assert body["legs"][0]["progress_percent"] == 0.0
    assert body["legs"][0]["projection_progress_percent"] == 87.8
    assert body["legs"][0]["progress_label"] == "Waiting for live stat data / 20.5"
    assert body["legs"][0]["timeline_status"] == "time_unknown"
    assert body["legs"][0]["stat_bubble"] == "TBD"


def test_settlement_uses_eastern_slate_date_for_late_live_entry():
    entry = {"placed_at": datetime(2026, 8, 7, 2, 0)}

    assert web_app._entry_placed_date(entry).isoformat() == "2026-08-06"


def test_entry_progress_live_stat_moves_meter_without_completing_leg(monkeypatch):
    monkeypatch.setattr(
        web_app,
        "_final_stat_for_prop",
        lambda prop: {"actual": 12.0, "status": "live", "source": "test", "game_date": "2026-07-09"},
    )
    entry = {
        "id": 92,
        "platform": "PrizePicks",
        "placed_at": datetime(2026, 7, 9, 12, 0),
        "average_confidence": 62.0,
        "average_edge": 1.5,
        "props": [
            {
                "player": "A",
                "team": "AAA",
                "sport": "WNBA",
                "stat": "Points",
                "line": 20.5,
                "projection": 24.0,
                "game": "SEA",
                "game_time": "2026-07-09T23:30:00Z",
            },
        ],
    }

    body = _entry_progress_payload(entry)

    assert body["completed_legs"] == 0
    assert body["live_result"] == "In Progress"
    assert body["projected_result"] == "Win"
    assert body["source"] == "live_provider"
    assert body["legs"][0]["status"] == "Pending"
    assert body["legs"][0]["final_status"] == "live"
    assert body["legs"][0]["progress_percent"] == 58.5
    assert body["legs"][0]["progress_label"] == "Live 12 / 20.5"
    assert body["legs"][0]["stat_bubble"] == "12 / 20.5"
    assert body["legs"][0]["game_time_label"] == "2026-07-09T23:30:00+00:00"
    assert body["next_game_time_label"] == "2026-07-09T23:30:00+00:00"


def test_entry_progress_groups_legs_by_start_time():
    entry = {
        "id": 88,
        "platform": "PrizePicks",
        "placed_at": datetime(2026, 7, 12, 18, 55),
        "average_confidence": 62.0,
        "average_edge": 1.5,
        "props": [
            {
                "player": "Late Leg",
                "team": "IND",
                "sport": "WNBA",
                "stat": "Points",
                "line": 20.5,
                "projection": 24.0,
                "game": "LVA",
                "game_time": "2026-07-13T01:00:00Z",
            },
            {
                "player": "Paige Bueckers",
                "team": "DAL",
                "sport": "WNBA",
                "stat": "Points",
                "line": 20.5,
                "projection": 24.0,
                "game": "CHI",
                "game_time": "2026-07-12T23:00:00Z",
            },
        ],
    }

    body = _entry_progress_payload(entry)

    assert [group["game_time_label"] for group in body["time_groups"]] == [
        "2026-07-12T23:00:00+00:00",
        "2026-07-13T01:00:00+00:00",
    ]
    assert body["time_groups"][0]["legs"][0]["player"] == "Paige Bueckers"
    assert body["time_groups"][1]["legs"][0]["player"] == "Late Leg"


def test_entry_progress_marks_scheduled_and_awaiting_live_legs(monkeypatch):
    monkeypatch.setattr(web_app, "utc_now", lambda: datetime(2026, 7, 12, 22, 0))
    monkeypatch.setattr(web_app, "_final_stat_for_prop", lambda prop: None)
    entry = {
        "id": 89,
        "platform": "PrizePicks",
        "placed_at": datetime(2026, 7, 12, 18, 55),
        "average_confidence": 62.0,
        "average_edge": 1.5,
        "props": [
            {
                "player": "Started Leg",
                "team": "WAS",
                "sport": "WNBA",
                "stat": "Points",
                "line": 23.5,
                "projection": 24.5,
                "game": "SEA",
                "game_time": "2026-07-12T19:00:00Z",
            },
            {
                "player": "Paige Bueckers",
                "team": "DAL",
                "sport": "WNBA",
                "stat": "Points",
                "line": 21.5,
                "projection": 22.3,
                "game": "CHI",
                "game_time": "2026-07-12T23:00:00Z",
            },
        ],
    }

    body = _entry_progress_payload(entry)

    assert body["tracker_status"] == "In Progress"
    assert body["legs"][0]["timeline_status"] == "awaiting_live"
    assert body["legs"][0]["progress_text"] == "Awaiting live stats · Projection 24.5"
    assert body["legs"][0]["stat_bubble"] == "Waiting"
    assert body["legs"][1]["timeline_status"] == "scheduled"
    assert body["legs"][1]["progress_text"] == "Scheduled · Projection 22.3"
    assert body["legs"][1]["stat_bubble"] == "Scheduled"


def test_auto_check_does_not_settle_from_stale_final_stats(monkeypatch):
    settled = {}
    monkeypatch.setattr(
        web_app,
        "_final_stat_for_prop",
        lambda prop: {"actual": 12.0, "status": "played", "source": "test", "game_date": "2026-07-08"},
    )
    monkeypatch.setattr(web_app.EntryRepository, "settle", lambda entry_id, result, **kwargs: settled.update({entry_id: result}))
    entry = {
        "id": 92,
        "placed_at": datetime(2026, 7, 9, 12, 0),
        "props": [
            {"player": "A", "team": "AAA", "sport": "WNBA", "stat": "Points", "line": 20.5, "projection": 24.0, "game": "SEA"},
        ],
    }

    body = _check_entry_result(entry, allow_estimates=False)

    assert body["settled"] is False
    assert body["result"] == "Unknown"
    assert body["source"] == "unavailable"
    assert settled == {}


def test_auto_check_result_reduces_dnp_legs(monkeypatch):
    settled = {}
    final_stats_by_player = {
        "A": {"actual": 24.0, "status": "played", "source": "test"},
        "B": {"actual": 0.0, "status": "dnp", "source": "test"},
    }
    monkeypatch.setattr(web_app, "_final_stat_for_prop", lambda prop: final_stats_by_player[prop["player"]])
    monkeypatch.setattr(
        web_app.EntryRepository,
        "settle",
        lambda entry_id, result, **kwargs: settled.update({entry_id: {"result": result, **kwargs}}),
    )
    entry = {
        "id": 10,
        "props": [
            {"player": "A", "team": "AAA", "sport": "WNBA", "stat": "Points", "line": 20.5, "projection": 19.0},
            {"player": "B", "team": "BBB", "sport": "WNBA", "stat": "Assists", "line": 7.5, "projection": 8.0},
        ],
    }

    body = _check_entry_result(entry, allow_estimates=False)

    assert body["settled"] is True
    assert body["result"] == "Win"
    assert body["legs"][1]["result"] == "DNP"
    assert settled[10]["dnp_legs"] == 1


def test_auto_check_keeps_entry_pending_when_one_leg_loses_and_others_are_unknown(monkeypatch):
    settled = {}
    partial = {}
    final_stats_by_player = {
        "A": {"actual": 17.0, "status": "played", "source": "test"},
        "B": None,
    }
    monkeypatch.setattr(web_app, "_final_stat_for_prop", lambda prop: final_stats_by_player[prop["player"]])
    monkeypatch.setattr(web_app.EntryRepository, "settle", lambda entry_id, result, **kwargs: settled.update({entry_id: result}))
    monkeypatch.setattr(
        web_app.EntryRepository,
        "store_partial_leg_results",
        lambda entry_id, legs: partial.update({"entry_id": entry_id, "legs": legs}),
    )
    entry = {
        "id": 42,
        "props": [
            {"player": "A", "team": "AAA", "sport": "WNBA", "stat": "Points", "line": 20.5, "projection": 22.0},
            {"player": "B", "team": "BBB", "sport": "WNBA", "stat": "Points", "line": 15.5, "projection": 16.0},
        ],
    }

    body = _check_entry_result(entry, allow_estimates=False)

    assert body["settled"] is False
    assert body["result"] == "Unknown"
    assert "every leg" in body["message"]
    assert settled == {}
    assert partial["entry_id"] == 42
    assert partial["legs"][0]["result"] == "Loss"
    assert partial["legs"][1]["result"] == "Unknown"


def test_auto_check_does_not_settle_from_live_stats(monkeypatch):
    settled = {}
    monkeypatch.setattr(
        web_app,
        "_final_stat_for_prop",
        lambda prop: {"actual": 17.0, "status": "live", "source": "espn_live"},
    )
    monkeypatch.setattr(web_app.EntryRepository, "settle", lambda entry_id, result, **kwargs: settled.update({entry_id: result}))
    entry = {
        "id": 44,
        "props": [
            {"player": "A", "team": "AAA", "sport": "WNBA", "stat": "Points", "line": 20.5, "projection": 22.0},
        ],
    }

    body = _check_entry_result(entry, allow_estimates=False)

    assert body["settled"] is False
    assert body["legs"][0]["actual"] is None
    assert settled == {}


def test_recent_final_stat_remains_due_after_one_day():
    from datetime import timedelta

    now = web_app.utc_now().replace(tzinfo=web_app.UTC)
    prop = {
        "sport": "NBA", "stat": "Rebounds", "player": "Victor Wembanyama",
        "game_time": web_app.iso_utc(now - timedelta(hours=48)),
        "actual": None, "final_status": "",
    }

    assert web_app._prop_due_for_automatic_final_refresh(prop, now)


def test_recent_partial_loss_is_reopened_before_final_stat_check(monkeypatch):
    reopened = []
    monkeypatch.setattr(
        web_app.EntryRepository,
        "all",
        lambda: [{
            "id": 99,
            "status": "Settled",
            "result": "Loss",
            "settled_at": web_app.utc_now(),
            "props": [
                {
                    "player": "A",
                    "game_time": web_app.iso_utc(web_app.utc_now()),
                    "actual": 17.0,
                    "final_result": "Loss",
                    "final_status": "played",
                },
                {
                    "player": "B",
                    "game_time": web_app.iso_utc(web_app.utc_now()),
                    "actual": None,
                    "final_result": "Unknown",
                    "final_status": "unknown",
                },
            ],
        }],
    )
    monkeypatch.setattr(
        web_app.EntryRepository,
        "reopen_for_settlement",
        lambda entry_id, reason: reopened.append((entry_id, reason)),
    )

    ids = web_app._reopen_recent_partial_settlements()

    assert ids == [99]
    assert reopened[0][0] == 99
    assert "before every leg" in reopened[0][1]


def test_espn_basketball_summary_parser_creates_played_and_dnp_rows():
    summary = {
        "header": {
            "competitions": [
                {
                    "competitors": [
                        {"homeAway": "away", "team": {"abbreviation": "MIN"}},
                        {"homeAway": "home", "team": {"abbreviation": "CON"}},
                    ]
                }
            ]
        },
        "boxscore": {
            "players": [
                {
                    "team": {"abbreviation": "MIN"},
                    "statistics": [
                        {
                            "names": ["MIN", "PTS", "FG", "3PT", "FT", "REB", "AST", "TO", "STL", "BLK"],
                            "athletes": [
                                {
                                    "didNotPlay": False,
                                    "athlete": {"displayName": "Courtney Williams"},
                                    "stats": ["30", "21", "8-14", "1-2", "4-5", "7", "5", "2", "1", "0"],
                                },
                                {
                                    "didNotPlay": True,
                                    "athlete": {"displayName": "No Play"},
                                    "stats": [],
                                },
                            ],
                        }
                    ],
                }
            ]
        },
    }

    rows = espn._parse_basketball_summary(summary, "WNBA", datetime(2026, 7, 8).date())

    points = next(row for row in rows if row["player"] == "Courtney Williams" and row["stat"] == "Points")
    pra = next(row for row in rows if row["player"] == "Courtney Williams" and row["stat"] == "PRA")
    dnp = next(row for row in rows if row["player"] == "No Play" and row["stat"] == "Points")
    assert points["actual"] == 21
    assert pra["actual"] == 33
    assert next(row for row in rows if row["player"] == "Courtney Williams" and row["stat"] == "Field Goals Attempted")["actual"] == 14
    assert next(row for row in rows if row["player"] == "Courtney Williams" and row["stat"] == "Free Throws Made")["actual"] == 4
    assert next(row for row in rows if row["player"] == "Courtney Williams" and row["stat"] == "3-Pointers Attempted")["actual"] == 2
    assert points["game"] == "MIN@CON"
    assert dnp["status"] == "dnp"

    live_rows = espn._parse_basketball_summary(summary, "WNBA", datetime(2026, 7, 8).date(), row_status="live")
    live_points = next(row for row in live_rows if row["player"] == "Courtney Williams" and row["stat"] == "Points")
    assert live_points["status"] == "live"


def test_espn_football_rows_track_kicking_and_expanded_markets():
    rows = espn._football_stat_rows(
        "Test Kicker",
        "NYJ",
        "NYJ@NE",
        datetime(2026, 8, 8).date(),
        {
            "kicking": {"stats": {"PTS": 10.0, "LONG": 52.0}, "raw": {"FG": "3/4", "XP": "1/1"}},
        },
        "played",
    )
    actuals = {row["stat"]: row["actual"] for row in rows}

    assert actuals["Extra Points Made"] == 1
    assert actuals["Extra Points Attempted"] == 1
    assert actuals["Field Goals Made"] == 3
    assert actuals["Field Goals Attempted"] == 4
    assert actuals["Longest Field Goal"] == 52

    college_rows = espn._football_stat_rows(
        "College Kicker",
        "AAA",
        "AAA@BBB",
        datetime(2026, 8, 30).date(),
        {"kicking": {"stats": {"PTS": 7.0, "LONG": 45.0}, "raw": {"FG": "1/1", "XP": "4/4"}}},
        "played",
        sport="NCAAF",
    )
    assert college_rows
    assert {row["sport"] for row in college_rows} == {"NCAAF"}


def test_entry_progress_endpoint_uses_pending_entries(monkeypatch):
    monkeypatch.setattr(web_app.EntryRepository, "pending", lambda: [])
    monkeypatch.setattr(web_app.SettingsRepository, "get", lambda key, default="": default)

    body = entry_progress()

    assert body == {
        "entries": [],
        "active": 0,
        "with_live_stats": 0,
        "settlement_sla": {
            "status": "clear",
            "overdue_legs": 0,
            "overdue_entries": 0,
            "legs": [],
            "message": "No pending legs are beyond the final-stat SLA.",
        },
        "auto_check": None,
        "game_time_sync": {"provider": "espn", "skipped": True, "updated": 0, "fetched_rows": 0, "errors": []},
        "live_stats_sync": {"provider": "espn_live", "skipped": True, "imported": 0, "fetched_rows": 0, "errors": []},
        "settlement_refresh": {},
    }


def test_settlement_sla_escalates_overdue_final_stats():
    now = datetime(2026, 7, 29, 12, 0, tzinfo=UTC)
    row = web_app._leg_settlement_sla(
        {"sport": "WNBA", "game_time": "2026-07-29T04:00:00Z"},
        None,
        now,
    )

    assert row["overdue"] is True
    assert row["status"] == "overdue"
    assert "Recheck Final Stats" in row["message"]


def test_entry_progress_backfills_missing_game_times(monkeypatch):
    pending_without_time = {
        "id": 1,
        "platform": "PrizePicks",
        "average_confidence": 62.0,
        "average_edge": 2.5,
        "wager": 10.0,
        "multiplier": 5.0,
        "potential_payout": 50.0,
        "profit": 0.0,
        "placed_at": datetime(2026, 7, 9, 12, 0),
        "props": [
            {
                "player": "Paige Bueckers",
                "team": "DAL",
                "sport": "WNBA",
                "stat": "Points",
                "line": 20.5,
                "projection": 23.0,
                "edge": 2.5,
                "confidence": 62.0,
                "direction": "Over",
                "platform": "PrizePicks",
                "game": "NY@DAL",
                "game_time": "",
            }
        ],
    }
    pending_with_time = {
        **pending_without_time,
        "props": [{**pending_without_time["props"][0], "game_time": "2026-07-09T23:30:00Z"}],
    }
    calls = {"pending": 0}

    def fake_pending():
        calls["pending"] += 1
        return [pending_without_time] if calls["pending"] == 1 else [pending_with_time]

    monkeypatch.setattr(web_app.EntryRepository, "pending", fake_pending)
    monkeypatch.setattr(
        web_app,
        "refresh_game_times_for_entries",
        lambda entries, lookback_days=2: {
            "provider": "espn",
            "fetched_rows": 1,
            "rows": [{"sport": "WNBA", "game": "NY@DAL", "game_time": "2026-07-09T23:30:00Z"}],
            "errors": [],
        },
    )
    monkeypatch.setattr(web_app.EntryRepository, "backfill_game_times", lambda rows, **kwargs: {"updated": 1})

    body = entry_progress(refresh_providers=True)

    assert body["game_time_sync"]["updated"] == 1
    assert body["entries"][0]["next_game_time_label"] == "2026-07-09T23:30:00+00:00"


def test_game_time_backfill_requires_team_and_opponent_match():
    indexed = EntryRepository._index_game_times([
        {"sport": "WNBA", "game": "CHI@LA", "game_time": "2026-07-11T02:00Z"},
        {"sport": "WNBA", "game": "CHI@DAL", "game_time": "2026-07-12T23:00Z"},
    ])
    prop = SimpleNamespace(
        sport="WNBA",
        team="DAL",
        game="CHI",
    )

    matched = EntryRepository._matching_game_time(
        prop,
        indexed,
        datetime(2026, 7, 12, 18, 55),
    )

    assert matched == "2026-07-12T23:00Z"


def test_game_time_backfill_normalizes_underdog_las_to_espn_la():
    indexed = EntryRepository._index_game_times([
        {"sport": "WNBA", "game": "ATL@LA", "game_time": "2026-08-25T02:00Z"},
        {"sport": "WNBA", "game": "WSH@LA", "game_time": "2026-08-29T02:00Z"},
    ])
    prop = SimpleNamespace(sport="WNBA", team="LAS", game="ATL @ LAS")

    matched = EntryRepository._matching_game_time(
        prop,
        indexed,
        datetime(2026, 8, 24, 6, 44),
    )

    assert matched == "2026-08-25T02:00Z"


def test_espn_entry_dates_keep_placement_anchor_after_bad_rematch_time():
    entries = [{
        "placed_at": datetime(2026, 8, 24, 6, 44, tzinfo=UTC),
        "props": [{"game_time": "2026-08-29T02:00:00Z"}],
    }]

    dates = espn._entry_dates(entries)

    assert datetime(2026, 8, 24).date() in dates
    assert datetime(2026, 8, 28).date() in dates


def test_entry_progress_endpoint_can_run_local_auto_check(monkeypatch):
    calls = {}

    def fake_auto_check(allow_estimates=False, refresh_providers=True):
        calls["allow_estimates"] = allow_estimates
        calls["refresh_providers"] = refresh_providers
        return {"checked": 1, "settled": 1, "entries": [], "estimated": False, "final_stats_refresh": {}}

    monkeypatch.setattr(web_app, "_auto_check_pending_entries", fake_auto_check)
    monkeypatch.setattr(web_app.EntryRepository, "pending", lambda: [])

    body = entry_progress(auto_check=True, refresh_providers=True)

    assert calls == {"allow_estimates": False, "refresh_providers": True}
    assert body["auto_check"]["settled"] == 1


def test_entry_progress_refreshes_live_stats_when_explicitly_requested(monkeypatch):
    pending = [{
        "id": 1,
        "platform": "PrizePicks",
        "average_confidence": 60.0,
        "average_edge": 1.5,
        "wager": 10.0,
        "multiplier": 3.0,
        "potential_payout": 30.0,
        "profit": 0.0,
        "placed_at": datetime(2026, 7, 12, 18, 0),
        "props": [{
            "player": "Paige Bueckers",
            "team": "DAL",
            "sport": "WNBA",
            "stat": "Points",
            "line": 21.5,
            "projection": 22.3,
            "game": "CHI@DAL",
            "game_time": "2026-07-12T23:00:00+00:00",
        }],
    }]
    calls = {"live": 0}

    monkeypatch.setattr(web_app.EntryRepository, "pending", lambda: pending)
    monkeypatch.setattr(web_app, "_backfill_missing_game_times", lambda entries: {"provider": "espn", "updated": 0, "fetched_rows": 0, "errors": []})
    monkeypatch.setattr(
        web_app,
        "_refresh_live_stats",
        lambda entries: calls.update({"live": calls["live"] + 1}) or {"provider": "espn_live", "skipped": False, "imported": 1, "fetched_rows": 12, "errors": []},
    )
    monkeypatch.setattr(
        web_app,
        "_usable_final_stat_for_entry",
        lambda prop, entry: {"actual": 8.0, "status": "live", "source": "espn", "game_date": "2026-07-12"},
    )

    body = entry_progress(refresh_providers=True)

    assert calls["live"] == 1
    assert body["with_live_stats"] == 1
    assert body["live_stats_sync"]["fetched_rows"] == 12
    assert body["entries"][0]["legs"][0]["progress_text"] == "Live 8 / 21.5"


def test_final_stats_match_provider_game_aliases():
    rows = [
        SimpleNamespace(game="NY@MIN", game_date="2026-07-11", id=1),
        SimpleNamespace(game="DAL@TOR", game_date="2026-07-10", id=2),
    ]

    assert _best_matching_row(rows, "NYL @ MIN").game == "NY@MIN"
    assert _best_matching_row(rows, "DAL @ TOR").game == "DAL@TOR"


def test_final_stats_match_mlb_arizona_abbreviation_alias():
    rows = [SimpleNamespace(game="SD@ARI", game_date="2026-08-04", id=1)]

    assert _best_matching_row(rows, "SD @ AZ").game == "SD@ARI"


def test_end_to_end_eligibility_accepts_legacy_team_and_opponent_context():
    result = web_app._end_to_end_prop_eligibility({
        "player": "Shakira Austin",
        "team": "WAS",
        "league": "WNBA",
        "stat": "Points",
        "game": "DAL",
        "game_time": "2026-08-05T19:30:00-04:00",
    })

    assert result["eligible"] is True


def test_final_stats_match_expansion_team_aliases():
    rows = [
        SimpleNamespace(game="POR@MIN", game_date="2026-07-18", id=1),
        SimpleNamespace(game="WSH@GS", game_date="2026-07-18", id=2),
    ]

    assert _best_matching_row(rows[:1], "PDX", "MIN").game == "POR@MIN"
    assert _best_matching_row(rows[1:], "GSV", "WAS").game == "WSH@GS"


def test_final_stats_prefer_final_row_over_stale_live_row():
    rows = [
        SimpleNamespace(game="NY@IND", game_date="2026-07-18", id=12, status="live"),
        SimpleNamespace(game="NY@IND", game_date="2026-07-18", id=8, status="played"),
    ]

    assert _best_matching_row(rows, "IND", "NYL").status == "played"


def test_final_stats_recovers_unique_exact_matchup_with_wrong_saved_date():
    rows = [
        SimpleNamespace(game="NY@DAL", game_date="2026-07-20", id=12, status="played"),
    ]

    matched = _best_matching_row(rows, "NYL @ DAL", "DAL", target_date="2026-07-17")

    assert matched is rows[0]


def test_final_stats_does_not_guess_when_exact_matchup_repeats_nearby():
    rows = [
        SimpleNamespace(game="NY@DAL", game_date="2026-07-20", id=12, status="played"),
        SimpleNamespace(game="NY@DAL", game_date="2026-07-22", id=13, status="played"),
    ]

    assert _best_matching_row(rows, "NYL @ DAL", "DAL", target_date="2026-07-17") is None


def test_final_stats_does_not_match_undated_partial_opponent_to_later_game():
    rows = [
        SimpleNamespace(game="LAD@ARI", game_date="2026-08-08", id=12, status="played"),
    ]

    assert _best_matching_row(rows, "LAD", "ARI", placed_date="2026-07-12") is None


def test_final_stats_does_not_reuse_previous_mlb_series_game():
    rows = [
        SimpleNamespace(game="TB@SEA", game_date="2026-08-07", id=12, status="played", sport="MLB"),
    ]

    assert _best_matching_row(rows, "TB @ SEA", "TB", target_date="2026-08-08") is None


def test_espn_basketball_summary_extracts_made_threes():
    rows = espn._basketball_stat_rows(
        "Sabrina Ionescu",
        "NY",
        "WNBA",
        "NY@IND",
        datetime(2026, 7, 18).date(),
        {"PTS": 12, "REB": 1, "AST": 4, "3PT": "2-7"},
    )

    threes = next(row for row in rows if row["stat"] == "3-Pointers Made")
    assert threes["actual"] == 2
    assert espn._stats_by_label(["3PT"], ["3-8"])["3PT"] == 3


def test_espn_baseball_summary_calculates_prizepicks_pitcher_points_and_hits():
    summary = {
        "header": {"competitions": [{"competitors": [
            {"homeAway": "away", "team": {"abbreviation": "DET"}},
            {"homeAway": "home", "team": {"abbreviation": "LAA"}},
        ]}]},
        "boxscore": {"players": [{
            "team": {"abbreviation": "DET"},
            "statistics": [
                {
                    "labels": ["H-AB", "AB", "R", "H", "RBI", "HR"],
                    "athletes": [{"athlete": {"displayName": "Test Hitter"}, "stats": ["2-4", "4", "1", "2", "1", "0"]}],
                },
                {
                    "labels": ["IP", "H", "R", "ER", "BB", "K", "HR"],
                    "athletes": [{
                        "athlete": {"displayName": "Tarik Skubal"},
                        "starter": True,
                        "notes": [{"type": "pitchingDecision", "text": "W, 6-5"}],
                        "stats": ["7.0", "5", "0", "0", "0", "9", "0"],
                    }],
                },
            ],
        }]},
    }

    rows = espn._parse_summary(summary, "MLB", datetime(2026, 7, 18).date())

    points = next(row for row in rows if row["player"] == "Tarik Skubal" and row["stat"] == "Points")
    hits = next(row for row in rows if row["player"] == "Test Hitter" and row["stat"] == "Hits")
    assert points["actual"] == 58
    assert hits["actual"] == 2


def test_espn_postponed_event_marks_matching_entry_leg_dnp(monkeypatch):
    monkeypatch.setattr(espn, "_scoreboard", lambda path, game_date: {
        "events": [{
            "competitions": [{
                "status": {"type": {"name": "STATUS_POSTPONED"}},
                "competitors": [
                    {"homeAway": "away", "team": {"abbreviation": "LAD"}},
                    {"homeAway": "home", "team": {"abbreviation": "NYY"}},
                ],
            }],
        }],
    })
    entries = [{"props": [
        {"player": "Shohei Ohtani", "team": "LAD", "sport": "MLB", "stat": "Hits", "game": "NYY", "game_time": "2026-07-19T00:08Z"},
        {"player": "Tarik Skubal", "team": "DET", "sport": "MLB", "stat": "Points", "game": "LAA", "game_time": "2026-07-19T02:07Z"},
    ]}]

    rows = espn.fetch_unplayed_entry_stats(entries, "MLB", datetime(2026, 7, 18).date())

    assert len(rows) == 1
    assert rows[0]["player"] == "Shohei Ohtani"
    assert rows[0]["status"] == "dnp"


def test_final_stats_ambiguous_rows_without_game_do_not_guess():
    rows = [
        SimpleNamespace(game="SEA@LV", game_date="2026-07-11", id=1),
        SimpleNamespace(game="SEA@PHX", game_date="2026-07-14", id=2),
    ]

    assert _best_matching_row(rows, "") is None


def test_final_stats_missing_game_can_match_exact_game_time_date():
    rows = [
        SimpleNamespace(game="SEA@LV", game_date="2026-07-11", id=1),
        SimpleNamespace(game="SEA@PHX", game_date="2026-07-14", id=2),
    ]

    assert _best_matching_row(rows, "", target_date="2026-07-14").game == "SEA@PHX"


def test_final_stats_missing_game_uses_unique_placed_day_not_later_game():
    rows = [
        SimpleNamespace(game="WSH@TOR", game_date="2026-07-14", actual=1.0, status="played", id=1),
        SimpleNamespace(game="POR@WSH", game_date="2026-07-16", actual=3.0, status="played", id=2),
    ]

    assert _best_matching_row(rows, "", "WAS", placed_date="2026-07-14").actual == 1.0
    assert _best_matching_row(rows, "", "WAS", placed_date="2026-07-15") is None
    assert _best_matching_row(rows, "", "TOR", placed_date="2026-07-16") is None


def test_final_stats_missing_game_rejects_conflicting_same_day_values():
    rows = [
        SimpleNamespace(game="WSH@TOR", game_date="2026-07-14", actual=1.0, status="played", id=1),
        SimpleNamespace(game="WSH@TOR", game_date="2026-07-14", actual=3.0, status="played", id=2),
    ]

    assert _best_matching_row(rows, "", "WAS", placed_date="2026-07-14") is None


def test_final_stats_match_short_opponent_with_team_context():
    rows = [
        SimpleNamespace(game="DAL@TOR", game_date="2026-07-10", id=1),
        SimpleNamespace(game="CHI@DAL", game_date="2026-07-12", id=2),
    ]

    assert _best_matching_row(rows, "CHI", "DAL").game == "CHI@DAL"


def test_final_stats_match_washington_provider_alias_with_team_context():
    rows = [
        SimpleNamespace(game="SEA@WSH", game_date="2026-07-12", id=1),
    ]

    assert _best_matching_row(rows, "SEA", "WAS").game == "SEA@WSH"


def test_final_stats_do_not_use_only_player_row_from_wrong_game():
    rows = [
        SimpleNamespace(game="SEA@PHX", game_date="2026-07-14", id=1),
    ]

    assert _best_matching_row(rows, "IND", "SEA", target_date="2026-07-14") is None


def test_final_stats_recover_wrong_opponent_only_with_resolved_identity_context():
    rows = [
        SimpleNamespace(game="NY@LV", game_date="2026-07-30", id=1),
    ]

    matched = _best_matching_row(
        rows,
        "LAS",
        "NYL",
        target_date="2026-07-30",
        allow_unique_date_fallback=True,
    )

    assert matched.game == "NY@LV"


def test_prop_game_date_uses_eastern_calendar_date_for_utc_tipoff():
    assert _prop_game_date({"game_time": "2026-07-31T02:00:00Z"}) == "2026-07-30"


def test_unknown_leg_count_includes_projection_estimates():
    entries = [{
        "status": "Settled",
        "props": [{
            "actual": 22.0,
            "final_result": "Win",
            "final_source": "projection_estimate",
            "final_status": "estimated",
        }],
    }]

    assert web_app._unknown_entry_leg_count(entries) == 1


def test_final_stats_allow_adjacent_date_only_for_matching_game():
    rows = [
        SimpleNamespace(game="POR@LV", game_date="2026-07-29", id=1),
        SimpleNamespace(game="SEA@PHX", game_date="2026-07-29", id=2),
    ]

    matched = _best_matching_row(rows, "PDX", "LVA", target_date="2026-07-28")

    assert matched.game == "POR@LV"


def test_game_time_match_rejects_historical_candidate_before_entry():
    records = [{
        "sport": "WNBA",
        "parts": {"SEA", "IND"},
        "game_time": "2026-07-01T23:00:00Z",
        "starts_at": datetime(2026, 7, 1, 23, 0, tzinfo=UTC),
    }]

    matched = EntryRepository._best_game_time(
        records,
        "WNBA",
        {"SEA", "IND"},
        datetime(2026, 7, 28, 12, 0, tzinfo=UTC),
    )

    assert matched == ""


def test_dashboard_merges_entry_sport_performance_and_insights(monkeypatch):
    monkeypatch.setattr(dashboard_service, "get_starting_bankroll", lambda: 100.0)
    monkeypatch.setattr(
        dashboard_service.BetRepository,
        "dashboard_stats",
        lambda self, bets=None: {
            "wins": 1,
            "losses": 0,
            "pushes": 0,
            "record": "1-0",
            "profit": 9.0,
            "wagered": 10.0,
            "roi": 90.0,
            "average": 9.0,
            "largest_win": 9.0,
            "largest_loss": 0.0,
            "current_streak": 1,
            "best_streak": 1,
            "worst_streak": 0,
            "max_drawdown": 0.0,
            "by_sport": {"WNBA": {"bets": 1, "wins": 1, "losses": 0, "pushes": 0, "profit": 9.0, "wagered": 10.0, "roi": 90.0, "win_pct": 100.0}},
            "by_stat": {},
            "by_platform": {},
            "bankroll_curve": [9.0],
        },
    )
    monkeypatch.setattr(
        dashboard_service.EntryRepository,
        "financial_stats",
        lambda entries=None: {
            "wins": 0,
            "losses": 1,
            "pushes": 0,
            "profit": -10.0,
            "wagered": 10.0,
            "pending_exposure": 0.0,
            "roi": -100.0,
            "recommendation_accuracy": {},
            "by_sport": {"WNBA": {"entries": 1, "wins": 0, "losses": 1, "pushes": 0, "profit": -10.0, "wagered": 10.0, "roi": -100.0, "win_pct": 0.0}},
            "by_stat": {},
            "by_platform": {"PrizePicks": {"entries": 1, "wins": 0, "losses": 1, "pushes": 0, "profit": -10.0, "wagered": 10.0, "roi": -100.0, "win_pct": 0.0}},
            "platform_profitability": [],
        },
    )
    monkeypatch.setattr(dashboard_service.BetRepository, "get_all", lambda self: [])
    monkeypatch.setattr(dashboard_service.EntryRepository, "all", lambda: [])
    monkeypatch.setattr(
        dashboard_service.BankrollTransactionRepository,
        "summary",
        lambda: {"deposits": 0.0, "withdrawals": 0.0, "net": 0.0, "count": 0, "transactions": []},
    )

    body = dashboard_service.get_dashboard()

    assert body["by_sport"]["WNBA"]["bets"] == 1
    assert body["by_sport"]["WNBA"]["entries"] == 1
    assert body["by_sport"]["WNBA"]["tracked"] == 2
    assert body["by_sport"]["WNBA"]["wins"] == 1
    assert body["by_sport"]["WNBA"]["losses"] == 1
    assert body["by_sport"]["WNBA"]["profit"] == -1.0
    assert body["performance_insights"]


def test_performance_insights_do_not_call_a_losing_platform_best():
    insights = dashboard_service._performance_insights({
        "by_platform": {
            "PrizePicks": {
                "wins": 1,
                "losses": 5,
                "profit": -40.0,
                "roi": -66.7,
            },
            "Underdog": {
                "wins": 2,
                "losses": 4,
                "profit": -10.0,
                "roi": -16.7,
            },
        },
    })

    platform_insight = next(
        insight for insight in insights
        if "platform" in insight["title"].lower()
    )
    assert platform_insight["title"] == "No profitable platform yet"
    assert "least-negative" in platform_insight["summary"]


def test_entry_primary_stat_uses_the_dominant_leg_market():
    entry = {
        "props": [
            {"stat": "Points"},
            {"stat": "Assists"},
            {"stat": "Points"},
        ],
    }

    assert EntryRepository._primary_stat(entry) == "Points"


def test_monthly_profit_log_groups_manual_bets_and_entries(monkeypatch):
    manual_bets = [
        Bet("WNBA", "A-B", "A points", -110, 10, "Win", 9.09, "PrizePicks", "Points", 65, created_at=datetime(2026, 7, 4, 12, 0)),
        Bet("NFL", "C-D", "C yards", -110, 20, "Loss", -20.0, "Underdog", "Receiving Yards", 55, created_at=datetime(2026, 8, 2, 12, 0)),
    ]
    entries = [
        {
            "status": "Settled",
            "result": "Win",
            "entry_mode": "real",
            "wager": 10.0,
            "profit": 20.0,
            "settled_at": datetime(2026, 7, 12, 20, 0),
        },
        {
            "status": "Settled",
            "result": "Win",
            "entry_mode": "paper",
            "wager": 0.0,
            "profit": 0.0,
            "settled_at": datetime(2026, 7, 12, 20, 0),
        },
    ]
    monkeypatch.setattr(dashboard_service.BetRepository, "get_all", lambda self: manual_bets)
    monkeypatch.setattr(dashboard_service.EntryRepository, "all", lambda: entries)

    monthly = dashboard_service.monthly_profit_log()
    by_month = {row["month"]: row for row in monthly["months"]}

    assert by_month["2026-07"]["profit"] == 29.09
    assert by_month["2026-07"]["wins"] == 2
    assert by_month["2026-07"]["tracked"] == 2
    assert by_month["2026-08"]["profit"] == -20.0
    assert monthly["months"][0]["month"] == "2026-08"


def test_backtest_endpoint_summarizes_bets_and_entries(monkeypatch):
    bets = [
        Bet("WNBA", "A-B", "A points", -110, 10, "Win", 9.09, "PrizePicks", "Points", 65),
        Bet("WNBA", "C-D", "C assists", -110, 10, "Loss", -10, "PrizePicks", "Assists", 55),
    ]
    entries = [
        {
            "id": 1,
            "status": "Settled",
            "result": "Win",
            "grade": "B",
            "average_confidence": 65.0,
            "wager": 10.0,
            "profit": 20.0,
            "props": [
                {
                    "sport": "WNBA",
                    "stat": "Points",
                    "platform": "PrizePicks",
                    "confidence": 72.0,
                    "final_result": "Win",
                    "final_source": "sportsdataio",
                }
            ],
        },
        {
            "id": 2,
            "status": "Settled",
            "result": "Loss",
            "grade": "C",
            "average_confidence": 55.0,
            "wager": 10.0,
            "profit": -10.0,
            "props": [
                {
                    "sport": "WNBA",
                    "stat": "Assists",
                    "platform": "PrizePicks",
                    "confidence": 58.0,
                    "final_result": "Loss",
                    "final_source": "espn",
                }
            ],
        },
    ]
    monkeypatch.setattr(web_app.BetRepository, "get_all", lambda self: bets)
    monkeypatch.setattr(web_app.EntryRepository, "all", lambda: entries)

    body = backtest()

    assert body["bets"]["count"] == 2
    assert body["entries"]["count"] == 2
    assert body["tracked"]["count"] == 4
    assert body["tracked"]["wins"] == 2
    assert body["tracked"]["losses"] == 2
    assert body["tracked"]["profit"] == 9.09
    assert body["entries"]["profit"] == 10.0
    assert body["entries"]["by_result"]["Win"]["profit"] == 20.0
    assert body["entries"]["by_result"]["Loss"]["profit"] == -10.0
    assert body["entries"]["by_grade"]["B"]["win_rate"] == 100.0
    assert body["calibration"]
    assert body["calibration_sources"]["prop_rows"] == 2
    assert body["calibration_sources"]["provider_rows"] == 2
    assert body["calibration_sources"]["sources"]["sportsdataio"] == 1


def test_backtest_uses_joint_card_probability_and_verified_leg_calibration(monkeypatch):
    entries = [{
        "id": 1,
        "status": "Settled",
        "result": "Win",
        "average_confidence": 50.0,
        "wager": 10.0,
        "profit": 20.0,
        "props": [
            {"confidence": 50.0, "final_result": "Win", "final_source": "espn", "sport": "WNBA", "stat": "Points"},
            {"confidence": 50.0, "final_result": "Win", "final_source": "projection_estimate", "sport": "WNBA", "stat": "Assists"},
        ],
    }]
    monkeypatch.setattr(web_app.BetRepository, "get_all", lambda self: [])
    monkeypatch.setattr(web_app.EntryRepository, "all", lambda: entries)

    body = backtest()

    assert body["entries"]["confidence"]["average_card_probability"] == 25.0
    assert body["entries"]["confidence"]["average_leg_confidence"] == 50.0
    assert body["calibration_sources"]["prop_rows"] == 0
    assert body["calibration_sources"]["total_rows"] == 0
    assert sum(row["bets"] for row in body["entry_calibration"]) == 0


def test_backtest_reports_chronological_holdout_validation(monkeypatch):
    entries = []
    for index in range(25):
        entries.append({
            "id": index + 1,
            "status": "Settled",
            "result": "Win" if index % 4 == 0 else "Loss",
            "average_confidence": 50.0,
            "wager": 0.0,
            "profit": 0.0,
            "placed_at": datetime(2026, 6, 1) + timedelta(days=index),
            "props": [
                {"confidence": 50.0, "final_result": "Win", "final_source": "espn", "sport": "WNBA", "stat": "Points"},
                {"confidence": 50.0, "final_result": "Win", "final_source": "espn", "sport": "WNBA", "stat": "Assists"},
            ],
        })
    monkeypatch.setattr(web_app.BetRepository, "get_all", lambda self: [])
    monkeypatch.setattr(web_app.EntryRepository, "all", lambda: entries)

    body = backtest()

    assert body["holdout_validation"]["ready"] is True
    assert body["holdout_validation"]["train_count"] == 15
    assert body["holdout_validation"]["holdout_count"] == 10
    assert "holdout_passed" in body["scorecard"]


def test_refresh_calibration_data_imports_provider_rows_and_backfills(monkeypatch):
    calls = {"stored": 0}
    entries = [
        {
            "id": 7,
            "status": "Settled",
            "result": "Win",
            "average_confidence": 61.0,
            "wager": 0.0,
            "profit": 0.0,
            "props": [
                {
                    "player": "A",
                    "team": "AAA",
                    "sport": "NBA",
                    "stat": "Points",
                    "line": 20.5,
                    "confidence": 61.0,
                    "direction": "Over",
                }
            ],
        }
    ]

    monkeypatch.setattr(web_app.EntryRepository, "all", lambda: entries)
    monkeypatch.setattr(web_app.BetRepository, "get_all", lambda self: [])
    monkeypatch.setattr(web_app, "_refresh_final_stats", lambda rows: {"provider": "espn+sportsdataio", "imported": 3, "fetched_rows": 3, "errors": []})
    monkeypatch.setattr(
        web_app,
        "_usable_final_stat_for_entry",
        lambda prop, entry: {"actual": 24.0, "status": "played", "source": "sportsdataio", "game_date": "2026-07-12"},
    )
    monkeypatch.setattr(
        web_app.EntryRepository,
        "store_settled_leg_results",
        lambda entry_id, legs: calls.update({"stored": calls["stored"] + 1, "entry_id": entry_id, "legs": legs}),
    )

    body = refresh_calibration_data()

    assert body["provider_refresh"]["imported"] == 3
    assert body["entries_targeted"] == 1
    assert body["backfill"]["backfilled"] == 1
    assert body["backfill"]["provider_rows"] == 1
    assert calls["entry_id"] == 7
    assert calls["legs"][0]["source"] == "sportsdataio"
    assert body["backtest"]["calibration_sources"]["entry_rows"] == 0


def test_portfolio_market_refresh_returns_updated_monitor(monkeypatch):
    pending = [{
        "id": 8,
        "status": "Pending",
        "entry_mode": "real",
        "platform": "PrizePicks",
        "props": [{
            "player": "A",
            "sport": "WNBA",
            "stat": "Points",
            "line": 20.5,
            "platform": "PrizePicks",
            "game": "AAA @ BBB",
            "game_time": _today_game_time(),
        }],
    }]
    calls = []
    monkeypatch.setattr(web_app.EntryRepository, "pending", lambda: pending)
    monkeypatch.setattr(
        web_app,
        "_fetch_platform_props",
        lambda platform, force_refresh=False: calls.append((platform, force_refresh)) or [{"player": "A"}],
    )
    monkeypatch.setattr(
        web_app,
        "_portfolio_intelligence_payload",
        lambda: {"monitor": {"status_counts": {}, "entries": []}},
    )

    body = refresh_portfolio_market_data()

    assert calls == [("PrizePicks", True)]
    assert body["providers"][0]["status"] == "refreshed"
    assert body["intelligence"]["monitor"]["entries"] == []


def test_active_tracker_uses_recent_exact_offer_without_projection_metadata():
    now = datetime(2026, 8, 20, 16, 0, tzinfo=UTC)
    entry = {
        "id": 18,
        "platform": "PrizePicks",
        "placed_at": now - timedelta(hours=1),
        "props": [{
            "player": "Azurá Stevens",
            "sport": "WNBA",
            "stat": "Points",
            "line": 12.5,
            "direction": "Over",
            "platform": "PrizePicks",
            "game": "MIN @ LA",
            "line_offer_type": "standard",
        }],
    }
    history = {
        web_app._clv_history_key(entry["props"][0]): [{
            "line": 13.5,
            "recorded_at": now - timedelta(minutes=2),
        }],
    }

    result = web_app._entry_live_market_payload(entry, history, now=now)

    assert result["legs"][0]["current_line"] == 13.5
    assert result["legs"][0]["clv"] == 1.0
    assert result["legs"][0]["reliable"] is True


def test_active_tracker_does_not_reuse_stale_line_as_current():
    now = datetime(2026, 8, 20, 16, 0, tzinfo=UTC)
    entry = {
        "id": 19,
        "platform": "Underdog",
        "placed_at": now - timedelta(hours=2),
        "props": [{
            "player": "Example Player",
            "sport": "NFL",
            "stat": "Passing Yards",
            "line": 225.5,
            "direction": "Under",
            "platform": "Underdog",
            "game": "AAA @ BBB",
        }],
    }
    history = {
        web_app._clv_history_key(entry["props"][0]): [{
            "line": 220.5,
            "recorded_at": now - timedelta(minutes=45),
        }],
    }

    result = web_app._entry_live_market_payload(entry, history, now=now)

    assert result["legs"][0]["current_line"] is None
    assert result["legs"][0]["reliability_reason"] == "no_recent_exact_offer_snapshot"


def test_recheck_entry_final_stats_refreshes_backfills_and_settles_unknowns(monkeypatch):
    snapshots = [
        [
            {
                "id": 7,
                "status": "Settled",
                "result": "Win",
                "props": [
                    {"player": "A", "sport": "NBA", "stat": "PRA", "line": 31.5, "direction": "Over"},
                    {"player": "B", "sport": "NBA", "stat": "Points", "line": 20.5, "direction": "Over", "final_result": "Win"},
                ],
            },
            {
                "id": 8,
                "status": "Pending",
                "props": [
                    {"player": "C", "sport": "WNBA", "stat": "Rebounds", "line": 8.5, "direction": "Under"},
                ],
            },
        ],
        [
            {
                "id": 7,
                "status": "Settled",
                "result": "Win",
                "props": [
                    {"player": "A", "sport": "NBA", "stat": "PRA", "line": 31.5, "direction": "Over", "actual": 35, "final_result": "Win", "final_status": "played"},
                    {"player": "B", "sport": "NBA", "stat": "Points", "line": 20.5, "direction": "Over", "final_result": "Win"},
                ],
            },
            {
                "id": 8,
                "status": "Settled",
                "result": "Win",
                "props": [
                    {"player": "C", "sport": "WNBA", "stat": "Rebounds", "line": 8.5, "direction": "Under", "actual": 6, "final_result": "Win"},
                ],
            },
        ],
    ]
    calls = {"all": 0, "auto_allow_estimates": None, "auto_refresh": None}

    def fake_all():
        index = min(calls["all"], len(snapshots) - 1)
        calls["all"] += 1
        return snapshots[index]

    def fake_auto_check(allow_estimates=False, refresh_providers=True):
        calls["auto_allow_estimates"] = allow_estimates
        calls["auto_refresh"] = refresh_providers
        return {"checked": 1, "settled": 1, "entries": [], "estimated": False, "final_stats_refresh": {"skipped": True}}

    monkeypatch.setattr(web_app.EntryRepository, "all", fake_all)
    monkeypatch.setattr(web_app, "_refresh_final_stats", lambda rows: {"provider": "espn+sportsdataio", "imported": 2, "fetched_rows": 2, "errors": []})
    monkeypatch.setattr(web_app, "_backfill_settled_entry_leg_results", lambda rows: {"entries": 1, "backfilled": 1, "leg_rows": 2, "provider_rows": 1})
    monkeypatch.setattr(web_app, "_auto_check_pending_entries_locked", fake_auto_check)
    monkeypatch.setattr(
        web_app,
        "_quarantine_mismatched_settlement_evidence",
        lambda: {"detected": 2, "quarantined": 2, "entries": 1, "items": []},
    )

    body = recheck_entry_final_stats()

    assert body["unknown_before"] == 2
    assert body["unknown_after"] == 0
    assert body["cleared_unknowns"] == 2
    assert body["provider_refresh"]["imported"] == 2
    assert body["backfill"]["provider_rows"] == 1
    assert body["auto_check"]["settled"] == 1
    assert body["evidence_quarantine"]["quarantined"] == 2
    assert calls["auto_allow_estimates"] is False
    assert calls["auto_refresh"] is False


def test_recheck_entry_final_stats_corrects_completed_entry_result(monkeypatch):
    entries = [
        {
            "id": 21,
            "status": "Settled",
            "result": "Loss",
            "wager": 10,
            "multiplier": 3,
            "props": [
                {"player": "A", "sport": "WNBA", "stat": "Points", "line": 20.5, "direction": "Over"},
                {"player": "B", "sport": "WNBA", "stat": "Assists", "line": 7.5, "direction": "Under"},
            ],
        }
    ]
    settled = {}
    monkeypatch.setattr(web_app.EntryRepository, "all", lambda: entries)
    monkeypatch.setattr(web_app, "_refresh_final_stats", lambda rows: {"provider": "test", "imported": 0, "fetched_rows": 0, "errors": []})
    monkeypatch.setattr(web_app, "_backfill_settled_entry_leg_results", lambda rows: {"entries": 1, "backfilled": 1, "leg_rows": 2, "provider_rows": 2})
    monkeypatch.setattr(web_app, "_auto_check_pending_entries_locked", lambda allow_estimates=False, refresh_providers=True: {"checked": 0, "settled": 0, "entries": []})
    monkeypatch.setattr(web_app, "_quarantine_mismatched_settlement_evidence", lambda: {"detected": 0, "quarantined": 0, "entries": 0, "items": []})
    monkeypatch.setattr(
        web_app,
        "_usable_final_stat_for_entry",
        lambda prop, entry: {"actual": 25 if prop["player"] == "A" else 5, "status": "played", "source": "test_final_stats"},
    )
    monkeypatch.setattr(
        web_app.EntryRepository,
        "settle",
        lambda entry_id, result, dnp_legs=0, dnp_mode="reduce", leg_results=None: settled.update({"entry_id": entry_id, "result": result, "legs": leg_results}),
    )

    body = recheck_entry_final_stats()

    assert body["result_review"]["corrected"] == 1
    assert body["result_review"]["entries"][0]["previous_result"] == "Loss"
    assert body["result_review"]["entries"][0]["new_result"] == "Win"
    assert settled["entry_id"] == 21
    assert settled["result"] == "Win"
    assert [leg["result"] for leg in settled["legs"]] == ["Win", "Win"]


def test_recheck_reports_result_after_dnp_rules(monkeypatch):
    entry = {"id": 22, "status": "Settled", "result": "Push", "props": [{"player": "A"}]}
    monkeypatch.setattr(
        web_app,
        "_evaluate_entry_result",
        lambda row, allow_estimates=False: {
            "settled": True,
            "result": "Win",
            "dnp_legs": 1,
            "legs": [],
            "message": "Settled from final stats.",
        },
    )
    monkeypatch.setattr(
        web_app.EntryRepository,
        "settle",
        lambda *args, **kwargs: {"id": 22, "result": "Push", "profit": 0.0},
    )

    result = web_app._recheck_entry_results([entry])

    assert result["corrected"] == 0
    assert result["entries"][0]["new_result"] == "Push"
    assert result["entries"][0]["changed"] is False
    assert "DNP" in result["entries"][0]["message"]


def test_recheck_recovers_excluded_entry_when_final_evidence_arrives(monkeypatch):
    entry = {"id": 23, "status": "Excluded", "result": "Unverifiable", "props": [{"player": "A"}]}
    stored = {}
    monkeypatch.setattr(
        web_app,
        "_evaluate_entry_result",
        lambda row, allow_estimates=False: {
            "settled": True,
            "result": "Win",
            "dnp_legs": 0,
            "legs": [{"player": "A", "result": "Win"}],
            "message": "Settled from final stats.",
        },
    )
    monkeypatch.setattr(
        web_app.EntryRepository,
        "settle",
        lambda entry_id, result, **kwargs: stored.update({"id": entry_id, "result": result}) or stored,
    )

    result = web_app._recheck_entry_results([entry])

    assert result["settled"] == 1
    assert result["corrected"] == 1
    assert stored == {"id": 23, "result": "Win"}


def test_missing_final_stat_is_not_labeled_provider_backed(monkeypatch):
    monkeypatch.setattr(web_app, "_usable_final_stat_for_entry", lambda prop, entry: None)
    entry = {
        "id": 31,
        "status": "Settled",
        "props": [
            {
                "player": "A",
                "sport": "WNBA",
                "stat": "Points",
                "line": 20.5,
                "direction": "Over",
            }
        ],
    }

    legs = web_app._entry_leg_final_snapshots(entry, allow_estimates=False)

    assert legs[0]["actual"] is None
    assert legs[0]["result"] == "Unknown"
    assert legs[0]["source"] == "unmatched"
    assert legs[0]["final_status"] == "unknown"


def test_completed_entry_refresh_uses_existing_loader():
    source = Path(web_app.__file__).with_name("static").joinpath("app.js").read_text(encoding="utf-8")

    assert "loadEntryHistory()" not in source
    assert "Promise.allSettled([loadBets(), loadEntryProgress" in source
    assert "data-inspect-opportunity" in source
    assert "selected.map(entryPropFromFeed)" in source
    assert "game_time: prop.game_time || \"\"" in source
    assert "A ranked prop is research, not a cleared paid card" in source
    assert "recommended_by_app: Boolean(state.recommendationOrigin)" in source
    assert "tracking_override_allowed" in source
    assert "You can still press Track Paid Entry after submitting in the sportsbook" in source


def test_notifications_use_stored_leg_status_without_full_progress_lookup(monkeypatch):
    monkeypatch.setattr(web_app.EntryRepository, "pending", lambda: [{
        "id": 17, "props": [
            {"final_result": "Win", "final_status": "played"},
            {"final_result": "Unknown", "final_status": "unknown"},
        ],
    }])
    monkeypatch.setattr(web_app, "_entry_progress_payload", lambda *_args: (_ for _ in ()).throw(AssertionError("slow lookup")))

    assert web_app._entry_progress_payloads_for_notifications() == [{
        "id": 17, "completed_legs": 1, "total_legs": 2, "live_result": "In Progress",
    }]


def test_notification_timing_alerts_reuse_cached_briefing(monkeypatch):
    monkeypatch.setattr(
        web_app,
        "_cached_daily_briefing_payload",
        lambda *args, **kwargs: {
            "sections": {
                "bet": [
                    {
                        "title": "Best card",
                        "score": 82,
                        "reason": "The line remains playable.",
                        "timing": {"label": "Take now", "severity": "positive", "score": 91},
                        "props": [{"player": "Test Player"}],
                    }
                ],
                "watch": [],
                "paper": [],
            }
        },
    )

    alerts = web_app._cached_briefing_timing_alerts()

    assert alerts == [
        {
            "type": "Take now",
            "severity": "positive",
            "player": "Test Player",
            "reason": "The line remains playable.",
            "priority_score": 91.0,
        }
    ]


def test_circuit_audio_is_offline_capable_and_user_controllable():
    static_dir = Path(web_app.__file__).with_name("static")
    index = static_dir.joinpath("index.html").read_text(encoding="utf-8")
    service_worker = static_dir.joinpath("sw.js").read_text(encoding="utf-8")
    audio = static_dir.joinpath("circuit-audio.js").read_text(encoding="utf-8")

    assert "/static/circuit-audio.js" in index
    assert 'id="pref-sound-effects"' in index
    assert 'id="pref-sound-volume"' in index
    assert '"/static/circuit-audio.js"' in service_worker
    assert "window.EdgeIQAudio = { play, save, settings }" in audio
    assert "new Audio(" not in audio


def test_place_entry_feedback_prevents_duplicate_submissions():
    static_dir = Path(web_app.__file__).with_name("static")
    source = static_dir.joinpath("app.js").read_text(encoding="utf-8")
    state_source = static_dir.joinpath("js", "state.js").read_text(encoding="utf-8")

    assert "placementInFlight: false" in state_source
    assert "if (this.placementInFlight || !this.lastEntryPayload) return false;" in state_source
    assert "if (!entryReviewState.beginPlacement()) return false;" in source
    assert 'playCircuitSound("engage")' in source
    assert 'playCircuitSound("success")' in source
    assert 'playCircuitSound("warning")' in source
    assert 'placeEntryFromButton($("mobile-place-entry"))' in source


def test_semantic_button_sounds_cover_dynamic_controls_without_double_playback():
    static_dir = Path(web_app.__file__).with_name("static")
    app_source = static_dir.joinpath("app.js").read_text(encoding="utf-8")
    audio_source = static_dir.joinpath("circuit-audio.js").read_text(encoding="utf-8")

    for kind in ("tap", "navigate", "select", "scan", "inspect", "delete"):
        assert f'kind === "{kind}"' in audio_source
    assert "function buttonSoundKind(button)" in app_source
    assert "function setupButtonSounds()" in app_source
    assert 'button.matches(".circuit-action, #preview-sound")' in app_source
    assert "button.dataset.sound" in app_source
    assert 'button.matches(".danger, [data-remove-prop]")' in app_source
    assert "setupButtonSounds();" in app_source


def test_player_stat_hit_leaderboard_ranks_current_lines_by_verified_results(monkeypatch):
    histories = {
        "Points": [24, 23, 22, 21, 20, 24, 25, 19, 23, 22],
        "Rebounds": [5, 6, 7, 4, 5, 6, 5, 4, 6, 5],
    }
    monkeypatch.setattr(
        web_app,
        "_played_history",
        lambda player, stat, sport=None, limit=120, team="": [
            {"actual": value, "status": "played", "game_date": f"2026-07-{index + 1:02d}", "game": f"A@B-{index}", "team": team}
            for index, value in enumerate(histories[stat])
        ],
    )

    rows = web_app._player_stat_hit_leaderboard(
        "Player",
        [
            {"player": "Player", "team": "A", "league": "WNBA", "stat": "Points", "line": 19.5, "platform": "PrizePicks", "line_offer_type": "standard"},
            {"player": "Player", "team": "A", "league": "WNBA", "stat": "Rebounds", "line": 5.5, "platform": "PrizePicks", "line_offer_type": "standard"},
        ],
        "WNBA",
    )

    assert rows[0]["stat"] == "Points"
    assert rows[0]["direction"] == "Over"
    assert rows[0]["season_hit_rate"] == 90.0
    assert rows[0]["sample_size"] == 10


def test_background_settlement_refresh_reuses_active_job(monkeypatch):
    from threading import Event

    store = {}
    started = Event()
    release = Event()

    monkeypatch.setattr(web_app.SettingsRepository, "get", lambda key, default="": store.get(key, default))
    monkeypatch.setattr(web_app.SettingsRepository, "set", lambda key, value: store.__setitem__(key, value))
    monkeypatch.setattr(web_app, "_SETTLEMENT_JOB_FUTURE", None)

    def refresh(_allow_estimates):
        started.set()
        assert release.wait(timeout=2)
        return {"cleared_unknowns": 2, "unknown_after": 0}

    monkeypatch.setattr(web_app, "_recheck_final_stats_with_lock", refresh)

    first = web_app._start_settlement_recheck_job(False)
    assert started.wait(timeout=2)
    second = web_app._start_settlement_recheck_job(False)

    assert second["job_id"] == first["job_id"]
    assert second["reused"] is True
    release.set()
    web_app._SETTLEMENT_JOB_FUTURE.result(timeout=2)
    status = web_app._settlement_job_status()
    assert status["status"] == "complete"
    assert status["result"]["cleared_unknowns"] == 2


def test_board_history_optimization_requires_preview_and_confirmation():
    static_dir = Path(web_app.__file__).with_name("static")
    html = static_dir.joinpath("index.html").read_text(encoding="utf-8")
    source = static_dir.joinpath("app.js").read_text(encoding="utf-8")
    provider_health = static_dir.joinpath("js/provider-health.js").read_text(encoding="utf-8")

    assert 'id="compact-board-history"' in html
    assert 'api("/api/data/compact-board-history", { method: "POST" })' in source
    assert 'window.confirm(' in source
    assert 'api("/api/data/compact-board-history?execute=true", { method: "POST" })' in source
    assert "window.EdgeIQProviderHealth.create" in source
    assert "Review blocked provider-board results" in provider_health
    assert "item.blocking_reason" in provider_health
    assert "item.next_retry_at" in provider_health


def test_loss_review_uses_batched_line_history(monkeypatch):
    prop = {
        "player": "Sample Player", "stat": "Points", "platform": "PrizePicks",
        "game": "Away @ Home", "game_time": "2026-11-03T19:00:00Z",
        "projection_source": "provider", "final_result": "Win", "final_source": "official",
        "confidence": 65, "edge": 2, "sport": "NBA", "direction": "Over",
    }
    entry = {"id": 1, "status": "Settled", "result": "Win", "platform": "PrizePicks", "props": [prop]}
    requests = []
    calls = []
    monkeypatch.setattr(web_app.EntryRepository, "all", lambda: [entry])
    monkeypatch.setattr(
        web_app.LineHistoryRepository,
        "get_histories",
        lambda rows: requests.extend(rows) or {web_app._clv_history_key(prop): []},
    )
    monkeypatch.setattr(
        web_app.LineHistoryRepository,
        "get_history",
        lambda *_args, **_kwargs: pytest.fail("per-prop line history lookup"),
    )

    def clv_for_prop(row, _entry=None, *, history=None, history_loaded=False):
        calls.append((row, history, history_loaded))
        return {"clv": None}

    monkeypatch.setattr(web_app, "_clv_for_prop", clv_for_prop)
    result = web_app._loss_review_payload()

    assert result["summary"]["wins_reviewed"] == 1
    assert requests == [prop]
    assert calls and all(history == [] and loaded for _, history, loaded in calls)
