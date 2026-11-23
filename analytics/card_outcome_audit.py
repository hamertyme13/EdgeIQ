from __future__ import annotations

from collections import defaultdict

from utils.entity_normalization import canonical_person_key

VERIFIED_SOURCES = {
    "espn", "nba_api", "statshawk", "balldontlie", "pandascore",
    "sportradar_tennis_v3", "verified_box_score",
}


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
            player = canonical_person_key(prop.get("player"))
            if usable and player and prop.get("game_time") and prop.get("game") and prop.get("line") is not None:
                key = (prop.get("sport"), player, prop.get("game_time"), prop.get("stat"), prop["line"], prop.get("direction"))
                unique_legs[key].add(outcome)
        if entry.get("status") == "Settled" and props and all(verified):
            all_hit[(mode, size)].append((probability, all(prop["final_result"] == "Win" for prop in props)))
    wins = sum(outcomes == {"Win"} for outcomes in unique_legs.values())
    losses = sum(outcomes == {"Loss"} for outcomes in unique_legs.values())
    return {
        "verified_legs": {"wins": wins, "losses": losses, "conflicts": len(unique_legs) - wins - losses},
        "decisions_with_unresolved_legs": incomplete_decisions,
        "card_results": [{"mode": mode, "legs": size, **result} for (mode, size), result in sorted(records.items())],
        "all_hit_calibration": [{
            "mode": mode, "legs": size, "samples": len(rows),
            "predicted_pct": round(sum(p for p, _ in rows) / len(rows), 1),
            "observed_pct": round(100 * sum(hit for _, hit in rows) / len(rows), 1),
            "brier": round(sum((p / 100 - hit) ** 2 for p, hit in rows) / len(rows), 4),
        } for (mode, size), rows in sorted(all_hit.items())],
    }
