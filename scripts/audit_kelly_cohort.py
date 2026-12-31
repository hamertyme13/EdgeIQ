"""Read-only evidence inventory for a historical Kelly replay."""

import argparse
import json
from collections import Counter, defaultdict
from datetime import UTC, datetime

from sqlalchemy import select

from analytics.card_outcome_audit import VERIFIED_SOURCES
from repository.database import SessionLocal
from repository.models.entry_model import EntryModel
from repository.models.entry_prop_model import EntryPropModel


def _object(value):
    try:
        value = json.loads(value) if isinstance(value, str) else value
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def evidence_gaps(entry, legs):
    audit = _object(entry.audit_snapshot)
    evidence = _object(audit.get("kelly_evidence"))
    payout = _object(evidence.get("payout"))
    probability = _object(evidence.get("probability"))
    gaps = []
    if payout.get("provider_verified") is not True:
        gaps.append("exact_provider_payout_missing")
    if probability.get("release_validated") is not True or not probability.get("settlement_outcomes"):
        gaps.append("validated_settlement_distribution_missing")
    placed, settled = entry.placed_at, entry.settled_at
    try:
        captured = datetime.fromisoformat(evidence["captured_at"])
        if captured.utcoffset() is None:
            raise ValueError
    except (KeyError, TypeError, ValueError):
        captured = None
    if not (placed and settled and captured
            and captured <= _as_utc(placed) < _as_utc(settled)):
        gaps.append("preplacement_evidence_timestamp_missing_or_invalid")
    if not legs or any(
        str(leg.final_source or "").strip().lower() not in VERIFIED_SOURCES
        or leg.final_result not in {"Win", "Loss", "Push", "DNP"}
        or (leg.final_result != "DNP" and leg.actual is None)
        for leg in legs
    ):
        gaps.append("verified_leg_results_incomplete")
    return gaps


def _as_utc(value):
    return value.replace(tzinfo=UTC) if value.utcoffset() is None else value.astimezone(UTC)


def audit(limit=250):
    if not 1 <= limit <= 1000:
        raise ValueError("Limit must be between 1 and 1000.")
    counts = Counter()
    candidates = 0
    with SessionLocal() as session:
        entries = session.scalars(select(EntryModel).where(
            EntryModel.status == "Settled", EntryModel.entry_mode == "real", EntryModel.wager > 0,
        ).order_by(EntryModel.settled_at.desc().nulls_last(), EntryModel.id.desc()).limit(limit)).all()
        legs = defaultdict(list)
        if entries:
            for leg in session.scalars(select(EntryPropModel).where(
                EntryPropModel.entry_id.in_([entry.id for entry in entries]),
            )):
                legs[leg.entry_id].append(leg)
        for entry in entries:
            gaps = evidence_gaps(entry, legs[entry.id])
            counts.update(gaps)
            candidates += not gaps
    return {
        "settled_paid_cards_reviewed": len(entries), "sample_limit": limit,
        "cards_passing_evidence_inventory": candidates, "evidence_gaps": dict(counts),
        "note": "Gap counts can overlap. Passing this inventory is not replay qualification.",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=250)
    print(json.dumps(audit(parser.parse_args().limit), indent=2, sort_keys=True))
