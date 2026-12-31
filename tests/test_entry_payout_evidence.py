from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from analytics.entry_recommendation import recommendation
from models.entry import Entry
from models.platform import Platform
from web.schemas.entries import EntryPayload


def power_play(schedule, **kwargs):
    props = [{"player": name, "sport": "NBA", "stat": "Points", "line": 20.5}
             for name in ("Player One", "Player Two")]
    return EntryPayload(props=props, payout_schedule=schedule, **kwargs)


def test_prizepicks_two_pick_power_accepts_displayed_all_hit_payout():
    assert power_play({"2": 2.7}).payout_schedule == {"2": 2.7}
    assert power_play({}).payout_schedule == {}


@pytest.mark.parametrize("ev", [-47.84, -0.01, 0])
def test_quoted_nonpositive_ev_cannot_keep_a_high_grade(ev):
    entry = Entry(Platform.PRIZEPICKS, [SimpleNamespace(confidence=90, edge=5, source_score=20)] * 2)
    assert recommendation(entry)["grade"] == "A"
    reviewed = recommendation(entry, {"source": "user_entered_payout", "expected_value": ev,
                                      "all_hit_probability": 43.47, "break_even_probability": 43.48})
    assert reviewed["grade"] == "F"
    assert reviewed["score"] < 55
    assert reviewed["components"]["calibrated_card_probability"] == 43.47


@pytest.mark.parametrize("schedule", [{"1": 1.5}, {"2": 3, "1": 1.5}, {"3": 3}, {"2": float("inf")}])
def test_prizepicks_two_pick_power_rejects_incompatible_schedule(schedule):
    with pytest.raises(ValidationError, match="two-correct payout"):
        power_play(schedule)


def test_power_validation_does_not_change_flex_schedule():
    assert power_play({"2": 3, "1": 1.5}, payout_type="flex").payout_schedule["1"] == 1.5


def test_prizepicks_flex_requires_all_positive_hit_tiers():
    with pytest.raises(ValidationError, match="full Flex payout table"):
        power_play({"2": 3}, payout_type="flex")
    assert power_play({"2": 3, "1": 0}, payout_type="flex").payout_schedule["1"] == 0


@pytest.mark.parametrize("schedule", [{"1": .5}, {"2": 2, "3": 3}, {"2": 2, "1": -1}])
def test_flex_schedule_requires_valid_tiers_and_all_hit_payout(schedule):
    with pytest.raises(ValidationError, match="Payout tiers must match"):
        power_play(schedule, payout_type="flex")
