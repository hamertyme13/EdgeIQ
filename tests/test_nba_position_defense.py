from dataclasses import replace
from datetime import UTC, datetime, timedelta

from analytics.nba_position_defense import PositionBoxScore, position_defense_shadow


def test_position_defense_requires_prior_verified_box_scores_and_caps_adjustment():
    cutoff = datetime(2026, 11, 28, tzinfo=UTC)
    prior = cutoff - timedelta(days=1)
    rows = [
        PositionBoxScore(f"{team}-{game}", "player", str(team), "G", prior, prior,
                         30 if team == 0 else 10, 30, True)
        for team in range(6) for game in range(10)
    ]

    def forecast(data):
        return position_defense_shadow(data, opponent_id="0", position_group="G",
                                       as_of=cutoff, base_projection=20)

    assert forecast(rows)["projection"] == 21
    assert forecast(rows)["shadow_only"]
    assert forecast(rows + [rows[0]])["opponent_games"] == 10
    for invalid in (
        replace(rows[0], final_at=cutoff),
        replace(rows[0], position_observed_at=cutoff),
        replace(rows[0], verified=False),
        replace(rows[0], position_group="F"),
    ):
        assert forecast([invalid, *rows[1:]])["projection"] is None
    assert forecast([*rows, replace(rows[0], points=15)])["projection"] is None
