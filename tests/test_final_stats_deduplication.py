import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import repository.repositories.final_stats_repository as final_stats_module
import repository.repositories.player_identity_repository as identity_module
from repository.database import Base
from repository.models.final_player_stat_model import FinalPlayerStatModel
from repository.models.player_feature_model import PlayerFeatureModel  # noqa: F401
from repository.repositories.final_stats_repository import FinalStatsRepository
from repository.repositories.player_identity_repository import PlayerIdentityRepository


@pytest.mark.parametrize(
    ("sport", "player", "team", "stat", "saved_game", "final_game", "game_time", "actual"),
    [
        ("NBA", "Jalen Brunson", "NYK", "Points", "NYK @ BOS", "NY@BOS", "2026-10-23T19:00:00-04:00", 19),
        ("NBA", "Dejounte Murray", "NOP", "Points + Assists", "NOP @ UTA", "NO@UTAH", "2026-10-23T21:30:00-04:00", 22),
        ("NBA", "Jalen Brunson", "NYK", "Rebounds", "ORL @ NYK", "ORL@NY", "2026-10-25T19:00:00-04:00", 3),
        ("NCAAF", "CJ Bailey", "NCST", "Passing Yards", "NCST @ STAN", "NCSU@STAN", "2026-10-23T23:00:00Z", 256),
        ("NCAAF", "John Mateer", "OKLA", "Passing Yards", "OKLA @ FLA", "OU@FLA", "2026-11-07T19:45:00-05:00", 207),
        ("NCAAM", "Tounde Yessoufou", "SJU", "Rebounds", "CLMB @ SJU", "COLU@SJU", "2026-12-01T18:30:00-05:00", 4),
        ("NCAAM", "MJ Collins Jr.", "CIN", "Points + Assists", "COOK @ CIN", "BCU@CIN", "2026-12-29T17:00:00-05:00", 14),
        ("NCAAF", "TJ Engleman Jr.", "ECU", "Rushing Yards", "ECU @ SCAR", "ECU@SC", "2026-12-29T14:00:00-05:00", 96),
    ],
)
def test_settlement_matches_provider_and_final_team_abbreviations(
    tmp_path, monkeypatch, sport, player, team, stat, saved_game, final_game, game_time, actual,
):
    _isolated_database(tmp_path, monkeypatch)
    FinalStatsRepository.upsert_many([{
        "player": player, "team": "OU" if player == "John Mateer" else team,
        "sport": sport, "stat": stat,
        "game": final_game, "game_date": game_time[:10], "actual": actual,
        "status": "played", "source": "espn",
    }])
    matched = FinalStatsRepository.find_result({
        "player": player, "team": team, "sport": sport, "stat": stat,
        "game": saved_game, "game_time": game_time,
    })
    assert matched is not None
    assert matched["actual"] == actual


@pytest.mark.parametrize(
    ("sport", "team", "final_team", "saved_game", "final_game"),
    [
        ("NFL", "LA", "LAR", "LA @ SF", "LAR@SF"),
        ("NFL", "JAC", "JAX", "PIT @ JAC", "PIT@JAX"),
        ("NCAAF", "TARL", "TAR", "SDAK @ TARL", "SDAK@TAR"),
        ("NCAAM", "BUT", "BTLR", "CONN @ BUT", "CONN@BTLR"),
    ],
)
def test_settlement_normalizes_both_player_team_and_matchup(
    tmp_path, monkeypatch, sport, team, final_team, saved_game, final_game,
):
    _isolated_database(tmp_path, monkeypatch)
    FinalStatsRepository.upsert_many([{
        "player": "Test Player", "team": final_team, "sport": sport, "stat": "Receiving Yards",
        "game": final_game, "game_date": "2026-12-12", "actual": 38, "status": "played", "source": "espn",
    }])
    prop = {
        "player": "Test Player", "team": team, "sport": sport, "stat": "Receiving Yards",
        "game": saved_game, "game_time": "2026-12-12T20:00:00-05:00",
    }
    assert FinalStatsRepository.find_result(prop)["actual"] == 38
    assert FinalStatsRepository.find_result({**prop, "game": f"{team} @ OTHER"}) is None
    assert FinalStatsRepository.find_result({**prop, "team": "OTHER"}) is None


def test_oklahoma_alias_does_not_match_a_different_opponent(tmp_path, monkeypatch):
    _isolated_database(tmp_path, monkeypatch)
    FinalStatsRepository.upsert_many([{
        "player": "John Mateer", "team": "OU", "sport": "NCAAF", "stat": "Passing Yards",
        "game": "OU@FLA", "game_date": "2026-11-07", "actual": 207,
        "status": "played", "source": "espn",
    }])
    assert FinalStatsRepository.find_result({
        "player": "John Mateer", "team": "OKLA", "sport": "NCAAF", "stat": "Passing Yards",
        "game": "OKLA @ TEX", "game_time": "2026-11-07T19:45:00-05:00",
    }) is None


def test_auto_settlement_uses_matching_espn_finals_across_team_aliases(tmp_path, monkeypatch):
    from web import app as web_app

    _isolated_database(tmp_path, monkeypatch)
    FinalStatsRepository.upsert_many([
        {
            "player": player, "team": team, "sport": "NCAAM", "stat": "Rebounds",
            "game": "COLU@SJU", "game_date": "2026-12-01", "source": "espn",
            "actual": actual, "status": "played",
        }
        for player, team, actual in [
            ("Tounde Yessoufou", "SJU", 4),
            ("Columbia Player", "COLU", 7),
        ]
    ])
    saved = {}
    monkeypatch.setattr(
        web_app.EntryRepository, "settle",
        lambda entry_id, result, **kwargs: saved.update(id=entry_id, result=result, **kwargs),
    )
    monkeypatch.setattr(web_app.ResearchEvidenceRepository, "record_outcome", lambda _: None)
    monkeypatch.setattr(web_app, "_record_settlement_audit", lambda *args: None)
    props = [
        {
            "player": player, "team": team, "sport": "NCAAM", "stat": "Rebounds",
            "game": "CLMB @ SJU", "game_time": "2026-12-01T18:30:00-05:00",
            "direction": "Over", "line": 6,
        }
        for player, team in [("Tounde Yessoufou", "SJU"), ("Columbia Player", "CLMB")]
    ]

    result = web_app._check_entry_result(
        {"id": 3329, "placed_at": "2026-12-01T16:00:00-05:00", "props": props},
        allow_estimates=False,
    )

    assert result["settled"] is True
    assert saved["result"] == "Loss"
    assert [(leg["actual"], leg["result"], leg["source"]) for leg in saved["leg_results"]] == [
        (4, "Loss", "espn"), (7, "Win", "espn"),
    ]


def test_settlement_rejects_wrong_final_team_for_same_player_and_game(tmp_path, monkeypatch):
    _isolated_database(tmp_path, monkeypatch)
    FinalStatsRepository.upsert_many([{
        "player": "Same Name", "team": "BOS", "sport": "NBA", "stat": "Points",
        "game": "BOS@NY", "game_date": "2026-11-07", "actual": 20,
        "status": "played", "source": "espn",
    }])
    assert FinalStatsRepository.find_result({
        "player": "Same Name", "team": "NYK", "sport": "NBA", "stat": "Points",
        "game": "BOS @ NYK", "game_time": "2026-11-07T19:00:00-05:00",
    }) is None
    assert FinalStatsRepository.find_result({
        "player": "Same Name", "team": "NYK", "sport": "NBA", "stat": "Points",
        "game": "", "game_time": "2026-11-07T19:00:00-05:00",
    }) is None


def test_settlement_accepts_accent_alias_on_matching_team_and_game(tmp_path, monkeypatch):
    _isolated_database(tmp_path, monkeypatch)
    FinalStatsRepository.upsert_many([{
        "player": "Azurá Stevens", "team": "LA", "sport": "WNBA", "stat": "Points",
        "game": "LA@MIN", "game_date": "2026-08-20", "actual": 14,
        "status": "played", "source": "espn",
    }])
    assert FinalStatsRepository.find_result({
        "player": "Azura Stevens", "team": "LAS", "sport": "WNBA", "stat": "Points",
        "game": "LAS @ MIN", "game_time": "2026-08-20T20:00:00-04:00",
    })["actual"] == 14


def test_exact_name_and_game_recovers_stale_identity_without_cross_game_match(tmp_path, monkeypatch):
    _isolated_database(tmp_path, monkeypatch)
    stale = PlayerIdentityRepository.resolve("Jabari Smith", "NBA", "HOU")
    FinalStatsRepository.upsert_many([{
        "player": "Jabari Smith Jr.", "team": "HOU", "sport": "NBA", "stat": "Points",
        "game": "HOU@SA", "game_date": "2026-10-23", "actual": 7,
        "status": "played", "source": "espn",
    }])
    prop = {
        "player": "Jabari Smith Jr.", "player_identity_id": stale["id"],
        "team": "HOU", "sport": "NBA", "stat": "Points",
        "game": "HOU @ SAS", "game_time": "2026-10-23T21:30:00-04:00",
    }
    assert FinalStatsRepository.find_result(prop)["actual"] == 7
    assert FinalStatsRepository.find_result({**prop, "game": "HOU @ NYK"}) is None


def _isolated_database(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'final-stats.db'}")
    session_local = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(final_stats_module, "SessionLocal", session_local)
    monkeypatch.setattr(identity_module, "SessionLocal", session_local)
    monkeypatch.setattr(PlayerIdentityRepository, "_schema_ready", True)
    Base.metadata.create_all(engine)
    return session_local


def test_final_stat_sync_updates_canonical_record_without_duplicate(tmp_path, monkeypatch):
    session_local = _isolated_database(tmp_path, monkeypatch)
    row = {
        "player": "Azura Stevens",
        "team": "LAS",
        "sport": "WNBA",
        "stat": "Points",
        "game": "LAS @ MIN",
        "game_date": "2026-08-20",
        "actual": 14,
        "status": "played",
        "source": "ESPN",
        "provider_player_id": "4433408",
    }
    first = FinalStatsRepository.upsert_many_report([row, dict(row)])
    second = FinalStatsRepository.upsert_many_report([{**row, "player": "Azurá Stevens", "actual": 16}])

    with session_local() as session:
        records = session.query(FinalPlayerStatModel).all()
    assert first == {"processed": 1, "inserted": 1, "updated": 0, "duplicates_removed": 0}
    assert second["inserted"] == 0
    assert second["updated"] == 1
    assert len(records) == 1
    assert records[0].actual == 16


def test_final_stat_sync_preserves_known_season_type(tmp_path, monkeypatch):
    session_local = _isolated_database(tmp_path, monkeypatch)
    row = {
        "player": "Test Player", "team": "BOS", "sport": "NBA",
        "stat": "Points", "game": "BOS@NYK", "game_date": "2026-10-21",
        "actual": 21, "source": "espn", "season_type": "regular",
    }
    FinalStatsRepository.upsert_many([row])
    FinalStatsRepository.upsert_many([{**row, "actual": 23, "season_type": None}])
    with session_local() as session:
        record = session.query(FinalPlayerStatModel).one()
        assert record.actual == 23
        assert record.season_type == "regular"


def test_nba_points_raw_history_retains_conflicting_provider_rows_for_review(tmp_path, monkeypatch):
    session_local = _isolated_database(tmp_path, monkeypatch)
    identity = PlayerIdentityRepository.resolve("Review Guard", "NBA", "BOS")
    with session_local() as session:
        for source, actual in (("espn", 25), ("nba_api", 29)):
            session.add(FinalPlayerStatModel(
                player="Review Guard", player_identity_id=identity["id"], team="BOS",
                sport="NBA", stat="Points", game="BOS @ NYK", game_date="2026-10-20",
                actual=actual, status="played", source=source, season_type="regular",
            ))
        session.commit()

    raw = FinalStatsRepository.history(
        "Review Guard", "Points", sport="NBA", limit=10,
        include_opportunity_context=False, deduplicate=False, include_entry_history=False,
    )
    default = FinalStatsRepository.history(
        "Review Guard", "Points", sport="NBA", limit=10,
        include_opportunity_context=False, include_entry_history=False,
    )

    assert {row["actual"] for row in raw} == {25, 29}
    assert len(default) == 1


def test_sport_cleanup_removes_existing_identity_duplicates(tmp_path, monkeypatch):
    session_local = _isolated_database(tmp_path, monkeypatch)
    identity = PlayerIdentityRepository.resolve("Test Player", "NFL", "BUF")
    with session_local() as session:
        for player in ("Test Player", "Tést Player"):
            session.add(FinalPlayerStatModel(
                player=player,
                player_identity_id=identity["id"],
                team="BUF",
                sport="NFL",
                stat="Receiving Yards",
                game="BUF @ NYJ",
                game_date="2026-09-01",
                actual=72,
                status="played",
                source="ESPN",
            ))
        session.commit()

    assert FinalStatsRepository.deduplicate_sport("NFL") == 1
    with session_local() as session:
        assert session.query(FinalPlayerStatModel).count() == 1


def test_sport_cleanup_keeps_verified_result_over_newer_live_row(tmp_path, monkeypatch):
    session_local = _isolated_database(tmp_path, monkeypatch)
    identity = PlayerIdentityRepository.resolve("Verified Player", "MLB", "NYM")
    shared = {
        "player": "Verified Player",
        "player_identity_id": identity["id"],
        "team": "NYM",
        "sport": "MLB",
        "stat": "Hits",
        "game": "NYM @ PHI",
        "game_date": "2026-09-02",
        "source": "ESPN",
    }
    with session_local() as session:
        session.add(FinalPlayerStatModel(**shared, actual=2, status="played"))
        session.flush()
        verified_id = session.query(FinalPlayerStatModel.id).scalar()
        session.add(FinalPlayerStatModel(**shared, actual=0, status="live"))
        session.commit()

    assert FinalStatsRepository.deduplicate_sport("MLB") == 1
    with session_local() as session:
        records = session.query(FinalPlayerStatModel).all()
    assert len(records) == 1
    assert records[0].id == verified_id
    assert records[0].status == "played"
    assert records[0].actual == 2
