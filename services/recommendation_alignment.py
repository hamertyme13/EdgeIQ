"""Match evaluations by exact offer, never by player name or line alone."""

from datetime import UTC, datetime, timedelta
from math import isfinite

from models.prop import Prop
from services.offer_snapshot import canonical_offer, parsed_utc
from utils.entity_normalization import canonical_matchup_key


def offer_key(row: dict) -> tuple | None:
    offer = canonical_offer(row)
    if not offer or not all(offer[k] for k in (
        "provider", "provider_offer_id", "provider_event_id", "player_key", "sport", "stat", "game_start",
    )):
        return None
    return (
        offer["provider"].casefold(), offer["provider_offer_id"], offer["provider_event_id"],
        offer["player_key"], offer["sport"], offer["stat"], offer["game_start"],
        canonical_matchup_key(offer["game"]), offer["line"], offer["offer_type"],
    )


def shared_picks(briefing: dict, *, now: datetime | None = None) -> dict[tuple, dict]:
    current = now or datetime.now(UTC)
    timestamp = parsed_utc(briefing.get("as_of"))
    snapshot = briefing.get("recommendation_snapshot_id")
    if not snapshot or not timestamp or not timedelta(0) <= current - timestamp <= timedelta(minutes=30):
        return {}
    if (briefing.get("cache") or {}).get("stale"):
        return {}
    matches = {}
    ambiguous = set()
    for row in briefing.get("top_opportunities") or []:
        key = offer_key(row)
        if not key or datetime.fromisoformat(key[6]) <= current or row.get("stale"):
            continue
        if (row.get("recommendation_freshness") or {}).get("status") == "expired":
            continue
        if row.get("direction") not in {"Over", "Under"} or row.get("recommendation_snapshot_id", snapshot) != snapshot:
            continue
        if row["direction"] not in (row.get("allowed_directions") or ["Over", "Under"]):
            continue
        if row["direction"] == "Under" and (row.get("is_premium_line") or key[-1] == "demon"):
            continue
        try:
            projection = float(row["projection"])
            confidence = float(row["confidence"])
        except (KeyError, ValueError, TypeError):
            continue
        if not isfinite(projection) or not 0 <= confidence <= 100:
            continue
        if key in matches:
            ambiguous.add(key)
        presentation = row.get("calibration_presentation") or {}
        if presentation.get("status") == "CALIBRATED":
            try:
                calibrated = float(presentation.get("calibrated_probability"))
                if float(presentation.get("sample_size") or 0) > 0 and 0 <= calibrated <= 100:
                    confidence = calibrated
            except (TypeError, ValueError):
                pass
        matches[key] = {**row, "confidence": confidence, "recommendation_snapshot_id": snapshot}
    return {key: row for key, row in matches.items() if key not in ambiguous}


def align_offers(rows: list[dict], picks: dict[tuple, dict], direction: str) -> list[dict]:
    aligned = []
    for raw in rows:
        key = offer_key(raw)
        pick = picks.get(key)
        if not pick or raw.get("stale"):
            aligned.append(raw)
            continue
        preferred = pick["direction"]
        allowed = raw.get("allowed_directions") or ["Over", "Under"]
        if preferred not in allowed or (raw.get("direction") and raw["direction"] != preferred):
            continue
        if direction != "Both" and direction != preferred:
            if direction in allowed and not raw.get("direction") and not raw.get("is_premium_line") and key[-1] != "demon":
                aligned.append({**raw, "direction": direction, "preferred_direction": preferred,
                                "recommendation_snapshot_id": pick["recommendation_snapshot_id"],
                                "projection": pick["projection"], "projection_source": pick.get("projection_source") or "line_model"})
            continue
        aligned.append({**raw, **{k: pick[k] for k in (
            "projection", "confidence", "direction", "auto_projected", "projection_source",
            "forecast_snapshot", "feature_as_of", "model_version", "recommendation_snapshot_id",
        ) if k in pick}, "preferred_direction": preferred, "_shared_pick": True})
    return aligned


def align_review(prop: Prop, submitted: dict, picks: dict[tuple, dict]) -> None:
    """Reuse the server snapshot only for the unchanged, recommended side."""
    pick = picks.get(offer_key(submitted))
    if not pick:
        return
    if submitted.get("offer_snapshot_id") and pick.get("offer_snapshot_id") and submitted["offer_snapshot_id"] != pick["offer_snapshot_id"]:
        return
    if submitted.get("projection") is not None and submitted["projection"] != pick["projection"]:
        return
    prop.preferred_direction = pick["direction"]
    if prop.direction != prop.preferred_direction or prop.projection != pick["projection"]:
        return
    prop.confidence = pick["confidence"]
    prop.forecast_paid_eligible = prop.forecast_paid_eligible and bool(pick.get("forecast_paid_eligible"))
    prop.forecast_snapshot = {**(prop.forecast_snapshot or {}), "shared_pick": True}
    prop.feature_as_of = str(pick.get("feature_as_of") or prop.feature_as_of)
