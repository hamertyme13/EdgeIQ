import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from scripts.score_kelly_shadow import score


def test_same_second_precision_mismatch_is_explained_but_not_scored():
    placed = datetime(2026, 12, 2, tzinfo=UTC)
    entry = SimpleNamespace(
        id=1, platform="PrizePicks", payout_type="standard",
        placed_at=placed, settled_at=placed + timedelta(hours=4),
        audit_snapshot={"kelly_shadow_forecast": {
            "schema_version": 1, "scope": "all_hit_on_decisive_legs_only",
            "card_key": "fixture", "model_version": "v1",
            "captured_at": (placed + timedelta(milliseconds=500)).isoformat(),
            "model_all_hit": .45, "independent_baseline_all_hit": .4,
        }},
    )
    report = score([entry], {}, cutoff=placed - timedelta(days=1))
    assert report["excluded"] == {"same_second_timestamp_precision_mismatch": 1}
    assert report["model_versions"] == {}


def test_shadow_scores_leg_outcomes_and_excludes_conflicting_repeats_and_voids():
    cutoff = datetime(2026, 12, 1, tzinfo=UTC)

    def entry(entry_id, key, offset=1):
        return SimpleNamespace(
            id=entry_id, platform="PrizePicks", payout_type="standard",
            placed_at=cutoff + timedelta(hours=3), settled_at=cutoff + timedelta(hours=7),
            audit_snapshot=json.dumps({"kelly_shadow_forecast": {
                "schema_version": 1, "scope": "all_hit_on_decisive_legs_only", "card_key": key,
                "model_version": "v1", "captured_at": (cutoff + timedelta(hours=offset)).isoformat(),
                "model_all_hit": 0.75 if offset == 1 else 0.25, "independent_baseline_all_hit": 0.5,
            }}),
        )

    def leg(result):
        return SimpleNamespace(final_source="ESPN", final_result=result, actual=22)

    rows = [entry(2, "a", 2), entry(1, "a"), entry(3, "b"), entry(4, "b"), entry(5, "c")]
    report = score(rows, {
        1: [leg("Win"), leg("Win")], 2: [leg("Win"), leg("Win")],
        3: [leg("Win"), leg("Loss")], 4: [leg("Win"), leg("Win")],
        5: [leg("Win"), leg("Push")],
    }, cutoff=cutoff)
    assert not report["eligible_for_live_kelly"]
    assert report["excluded"] == {"duplicate_card": 2, "conflicting_card_results": 1, "push_or_void": 1}
    assert report["model_versions"]["v1"]["samples"] == 1
    assert report["model_versions"]["v1"]["model_brier"] == 0.125
