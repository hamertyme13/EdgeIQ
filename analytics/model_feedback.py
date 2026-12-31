from __future__ import annotations

from dataclasses import replace

from analytics.outcome_learning import verified_prop
from analytics.prediction_evidence import deduplicate_outcomes
from repository.repositories.entry_repository import EntryRepository
from utils.stat_normalization import stat_key


def feedback_line_type(prop: object) -> str:
    """Do not pool unclassified alternates or contradictory offer labels with standard lines."""
    def value(key: str, default=None):
        return prop.get(key, default) if isinstance(prop, dict) else getattr(prop, key, default)

    kind = str(value("line_offer_type") or value("odds_type") or "standard").strip().lower()
    discounted = bool(value("is_discounted_line")) or kind in {"goblin", "discounted"}
    premium = bool(value("is_premium_line")) or kind in {"demon", "premium"}
    if discounted and premium:
        return "unknown"
    if discounted:
        return "discounted"
    if premium:
        return "premium"
    return "standard" if kind == "standard" and not value("adjusted_line") else "unknown"


def with_line_feedback(prop, adjustment: float):
    before = float(prop.confidence)
    after = round(max(0.0, min(100.0, before + adjustment)), 2)
    snapshot = prop.forecast_snapshot or {}
    return replace(prop, confidence=after, forecast_snapshot={
        **snapshot,
        "line_feedback": {
            "line_type": feedback_line_type(prop),
            "before": round(before, 2),
            "adjustment": round(after - before, 2),
            "after": after,
            "shared": bool(snapshot.get("shared_pick")),
        },
    })


def settled_feedback_entries() -> list[dict]:
    rows = []
    for entry in EntryRepository.all():
        if entry.get("status") != "Settled":
            continue
        props = [prop for prop in entry.get("props") or [] if verified_prop(prop)]
        if props:
            rows.append({**entry, "props": props})
    return rows


def feedback_adjustment(
    confidence: float,
    prop: object | None = None,
    entries: list[dict] | None = None,
) -> float:
    entries = entries if entries is not None else settled_feedback_entries()
    band_floor = int(confidence // 10) * 10
    sample = _segment_prop_sample(entries, prop, band_floor)
    if len(sample) < 20:
        return 0.0

    actual = sum(1 for row in sample if row["result"] == "Win") / len(sample) * 100
    predicted = sum(float(row.get("confidence") or 0) for row in sample) / len(sample)
    return round(max(-5.0, min(5.0, (actual - predicted) * 0.20)), 2)


def _segment_prop_sample(entries: list[dict], prop: object | None, band_floor: int) -> list[dict]:
    line_type = feedback_line_type(prop)
    if prop is None or line_type == "unknown":
        return []

    target = _prop_segments(prop)
    rows: list[dict] = []
    for entry in entries:
        for row in entry.get("props") or []:
            if feedback_line_type(row) != line_type:
                continue
            result = row.get("final_result") or row.get("result") or ""
            confidence = row.get("confidence")
            if (
                result not in {"Win", "Loss"}
                or confidence in (None, "")
                or not verified_prop(row)
            ):
                continue
            if int(float(confidence) // 10) * 10 != band_floor:
                continue
            segments = _row_segments(row)
            match_score = sum(1 for key in ("sport", "stat", "platform", "direction") if target.get(key) and target.get(key) == segments.get(key))
            if match_score >= 2:
                rows.append({
                    **row,
                    "confidence": float(confidence),
                    "result": result,
                    "match_score": match_score,
                })

    rows.sort(key=lambda row: row["match_score"], reverse=True)
    return deduplicate_outcomes(rows)


def _prop_segments(prop: object) -> dict:
    player = getattr(prop, "player", None)
    stat = getattr(prop, "stat", "")
    platform = getattr(prop, "platform", "")
    return {
        "sport": str(getattr(player, "sport", "") or "").upper(),
        "stat": stat_key(getattr(stat, "value", stat)),
        "platform": str(getattr(platform, "value", platform) or "").lower(),
        "direction": str(getattr(prop, "direction", "") or "").lower(),
    }


def _row_segments(row: dict) -> dict:
    return {
        "sport": str(row.get("sport", "") or "").upper(),
        "stat": stat_key(row.get("stat", "")),
        "platform": str(row.get("platform", "") or "").lower(),
        "direction": str(row.get("direction", "") or "").lower(),
    }
