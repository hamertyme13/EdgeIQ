from repository.bet_repository import BetRepository
from repository.database import SessionLocal
from repository.models.entry_model import EntryModel
from repository.models.entry_prop_model import EntryPropModel
from repository.repositories.entry_repository import EntryRepository


def test_repository_can_count_bets():
    repo = BetRepository()

    assert isinstance(repo.count(), int)


def test_game_time_backfill_reports_player_name_without_crashing() -> None:
    with SessionLocal() as session:
        entry = EntryModel(
            platform="PrizePicks",
            average_confidence=55.0,
            average_edge=1.0,
            status="Pending",
            result="",
        )
        session.add(entry)
        session.flush()
        session.add(EntryPropModel(
            entry_id=entry.id,
            player_name="Backfill Player",
            team="AAA",
            sport="MLB",
            stat="Hits",
            line=0.5,
            direction="Over",
            platform="PrizePicks",
            game="AAA @ BBB",
            game_time="",
        ))
        session.commit()

    result = EntryRepository.backfill_game_times([{
        "sport": "MLB",
        "game": "AAA @ BBB",
        "game_time": "2026-08-17T19:10:00-04:00",
    }], pending_only=True)

    assert result["updated"] == 1
    assert result["repairs"][0]["player"] == "Backfill Player"


def test_schedule_recovery_does_not_retarget_exact_offer():
    start = "2026-11-21T20:30:00Z"
    with SessionLocal() as session:
        entry = EntryModel(platform="PrizePicks", average_confidence=55.0, average_edge=1.0, status="Pending", result="")
        session.add(entry)
        session.flush()
        prop = EntryPropModel(
            entry_id=entry.id, player_name="Dustin Wolf", team="CGY", sport="NHL",
            stat="Saves", line=20.5, platform="PrizePicks", game="CHI @ CGY",
            game_time=start, provider_offer_id="17277778",
        )
        session.add(prop)
        session.commit()
        prop_id = prop.id
    EntryRepository.backfill_game_times(
        [{"sport": "NHL", "game": "CHI @ CGY", "game_time": "2026-11-24T00:30:00Z"}],
        pending_only=True, overwrite=True,
    )
    with SessionLocal() as session:
        assert session.get(EntryPropModel, prop_id).game_time == start
