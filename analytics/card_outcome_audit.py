from __future__ import annotations

from collections import defaultdict

from utils.entity_normalization import canonical_person_key

VERIFIED_SOURCES = {
    "espn", "nba_api", "statshawk", "balldontlie", "pandascore",
    "sportradar_tennis_v3", "verified_box_score",
}


def standard_line_accuracy(entries: list[dict]) -> dict:
    """Count distinct verified picks per mode, and settled standard-only cards once each."""
    result = {}
    for mode in ("paper", "paid"):
        cards = {"wins": 0, "losses": 0, "pending": 0, "pushes": 0, "mixed_excluded": 0}
        legs = defaultdict(set)
        for entry in entries:
            if entry.get("recommended_by_app") is not True or entry.get("status") not in {"Pending", "Settled"}:
                continue
            if str(entry.get("entry_mode")).lower() not in ({"paper"} if mode == "paper" else {"real", "paid"}):
                continue
            props = entry.get("props") or []
            standard = [
                p for p in props if str(p.get("line_offer_type") or "").strip().lower() == "standard"
                and not any(p.get(flag) for flag in ("adjusted_line", "is_discounted_line", "is_premium_line"))
            ]
            for prop in standard:
                key = _verified_pick_key(prop)
                if key:
                    legs[key].add(prop["final_result"])
            if not standard or len(standard) != len(props):
                cards["mixed_excluded"] += 1
            elif entry["status"] == "Pending":
                cards["pending"] += 1
            elif entry.get("result") in {"Win", "Loss", "Push"}:
                cards[{"Win": "wins", "Loss": "losses", "Push": "pushes"}[entry["result"]]] += 1
        result[mode] = {"props": _pick_counts(legs), "cards": cards}
    return result


def _verified_pick_key(prop: dict) -> tuple | None:
    player = canonical_person_key(prop.get("player"))
    if (str(prop.get("final_source") or "").strip().lower() not in VERIFIED_SOURCES
            or prop.get("actual") is None or prop.get("final_result") not in {"Win", "Loss"}
            or not player or not prop.get("game_time") or not prop.get("game") or prop.get("line") is None):
        return None
    return (prop.get("sport"), player, prop["game_time"], prop.get("stat"), prop["line"], prop.get("direction"))


def _pick_counts(legs: dict) -> dict:
    wins = sum(outcomes == {"Win"} for outcomes in legs.values())
    losses = sum(outcomes == {"Loss"} for outcomes in legs.values())
    return {"wins": wins, "losses": losses, "conflicts": len(legs) - wins - losses}


def audit_card_outcomes(evaluated: list[tuple[dict, float]]) -> dict:
    records = defaultdict(lambda: {"wins": 0, "losses": 0})
    all_hit = defaultdict(list)
    unique_legs = defaultdict(set)
    incomplete_decisions = 0
    for entry, probability in evaluated:
        props = entry.get("props") or []
        size = len(props)
        mode = "paper" if str(entry.get("entry_mode") or "").lower() == "paper" else "paid"
        result = entry.get("result")
        if entry.get("status") == "Settled" and result in {"Win", "Loss"}:
            records[(mode, size)]["wins" if result == "Win" else "losses"] += 1
            incomplete_decisions += int(not props or any(
                prop.get("final_result") not in {"Win", "Loss", "Push", "DNP"} for prop in props
            ))
        verified = []
        for prop in props:
            outcome = prop.get("final_result")
            usable = (str(prop.get("final_source") or "").strip().lower() in VERIFIED_SOURCES
                      and prop.get("actual") is not None and outcome in {"Win", "Loss"})
            verified.append(usable)
            key = _verified_pick_key(prop)
            if key:
                unique_legs[key].add(outcome)
        if entry.get("status") == "Settled" and props and all(verified):
            all_hit[(mode, size)].append((probability, all(prop["final_result"] == "Win" for prop in props)))
    return {
        "verified_legs": _pick_counts(unique_legs),
        "decisions_with_unresolved_legs": incomplete_decisions,
        "card_results": [{"mode": mode, "legs": size, **result} for (mode, size), result in sorted(records.items())],
        "all_hit_calibration": [{
            "mode": mode, "legs": size, "samples": len(rows),
            "predicted_pct": round(sum(p for p, _ in rows) / len(rows), 1),
            "observed_pct": round(100 * sum(hit for _, hit in rows) / len(rows), 1),
            "brier": round(sum((p / 100 - hit) ** 2 for p, hit in rows) / len(rows), 4),
        } for (mode, size), rows in sorted(all_hit.items())],
    }
