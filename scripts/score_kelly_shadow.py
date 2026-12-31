"""Score frozen PrizePicks two-pick all-hit diagnostics, not live Kelly."""

import argparse
import json
from collections import Counter, defaultdict
from datetime import datetime
from math import isfinite

from sqlalchemy import func, select

from analytics.card_outcome_audit import VERIFIED_SOURCES
from analytics.kelly_probability_validation import SettlementForecast, evaluate_holdout
from repository.database import SessionLocal
from repository.models.entry_model import EntryModel
from repository.models.entry_prop_model import EntryPropModel
from scripts.audit_kelly_cohort import _as_utc, _object


def score(entries, legs_by_entry, *, cutoff):
    if cutoff.utcoffset() is None:
        raise ValueError("The holdout cutoff must include a timezone.")
    skipped = Counter()
    cohorts = defaultdict(dict)
    conflicts = defaultdict(set)
    for entry in entries:
        shadow = _object(_object(entry.audit_snapshot).get("kelly_shadow_forecast"))
        if (shadow.get("schema_version") != 1 or shadow.get("scope") != "all_hit_on_decisive_legs_only"
                or entry.platform != "PrizePicks" or entry.payout_type != "standard"):
            skipped["unsupported_snapshot"] += 1
            continue
        try:
            captured = datetime.fromisoformat(shadow["captured_at"])
            placed, settled = _as_utc(entry.placed_at), _as_utc(entry.settled_at)
            model = float(shadow["model_all_hit"])
            baseline = float(shadow["independent_baseline_all_hit"])
            key, version = shadow["card_key"], shadow["model_version"]
            if (not isinstance(key, str) or not key or not isinstance(version, str) or not version
                    or captured.utcoffset() is None
                    or not all(isfinite(p) and 0 < p < 1 for p in (model, baseline))):
                raise ValueError
        except (AttributeError, KeyError, TypeError, ValueError):
            skipped["invalid_snapshot_fields"] += 1
            continue
        if captured <= cutoff:
            skipped["outside_holdout"] += 1
            continue
        if settled <= placed:
            skipped["invalid_placement_settlement_order"] += 1
            continue
        if captured > placed:
            same_recorded_second = placed.microsecond == 0 and captured.replace(microsecond=0) == placed
            reason = "same_second_timestamp_precision_mismatch" if same_recorded_second else "forecast_after_placement"
            skipped[reason] += 1
            continue
        legs = legs_by_entry.get(entry.id, [])
        if len(legs) != 2 or any(
            str(leg.final_source or "").strip().lower() not in VERIFIED_SOURCES for leg in legs
        ):
            skipped["unverified_or_incomplete_legs"] += 1
            continue
        if any(leg.final_result in {"Push", "DNP"} for leg in legs):
            skipped["push_or_void"] += 1
            continue
        if any(leg.final_result not in {"Win", "Loss"} or leg.actual is None for leg in legs):
            skipped["unverified_or_incomplete_legs"] += 1
            continue
        observed = "all_hit" if all(leg.final_result == "Win" for leg in legs) else "not_all_hit"
        row = SettlementForecast(
            key, captured, placed, settled,
            {"all_hit": model, "not_all_hit": 1 - model},
            {"all_hit": baseline, "not_all_hit": 1 - baseline},
            observed, True,
        )
        conflicts[version, key].add(observed)
        saved = cohorts[version].get(key)
        if saved:
            skipped["duplicate_card"] += 1
        if not saved or row.forecast_at < saved.forecast_at:
            cohorts[version][key] = row

    reports = {}
    for version, rows in sorted(cohorts.items()):
        usable = [row for key, row in rows.items() if len(conflicts[version, key]) == 1]
        skipped["conflicting_card_results"] += len(rows) - len(usable)
        reports[version] = evaluate_holdout(
            usable, trained_through=cutoff, outcomes=frozenset({"all_hit", "not_all_hit"}),
        )
    return {
        "scope": "all_hit_on_decisive_legs_only", "eligible_for_live_kelly": False,
        "entries_reviewed": len(entries), "excluded": dict(skipped), "model_versions": reports,
    }


def audit(*, cutoff, limit=250):
    if not 1 <= limit <= 1000:
        raise ValueError("Limit must be between 1 and 1000.")
    with SessionLocal() as session:
        filters = (
            EntryModel.platform == "PrizePicks",
            EntryModel.payout_type == "standard",
            EntryModel.audit_snapshot.contains('"kelly_shadow_forecast"'),
        )
        pending = session.scalar(select(func.count()).select_from(EntryModel).where(
            *filters, EntryModel.status == "Pending",
        ))
        entries = session.scalars(select(EntryModel).where(
            *filters, EntryModel.status == "Settled",
        ).order_by(EntryModel.settled_at.desc().nulls_last(), EntryModel.id.desc()).limit(limit)).all()
        legs = defaultdict(list)
        if entries:
            for leg in session.scalars(select(EntryPropModel).where(
                EntryPropModel.entry_id.in_([entry.id for entry in entries]),
            )):
                legs[leg.entry_id].append(leg)
        return score(entries, legs, cutoff=cutoff) | {
            "sample_limit": limit, "pending_with_snapshot": int(pending or 0),
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cutoff", required=True, type=datetime.fromisoformat)
    parser.add_argument("--limit", type=int, default=250)
    args = parser.parse_args()
    print(json.dumps(audit(cutoff=args.cutoff, limit=args.limit), indent=2, sort_keys=True))
