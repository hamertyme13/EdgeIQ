"""Score matched NBA offers against frozen ESPN evidence, offline."""

import argparse
import json
from collections import Counter
from datetime import datetime
from hashlib import sha256
from pathlib import Path

from analytics.simlab_nba import NBAObservation
from analytics.simlab_nba_validation import NBATarget, evaluate_nba_baselines


def read_capture(path: Path) -> tuple[dict, str]:
    raw = path.read_bytes()
    payload = json.loads(raw)
    if payload.get("schema_version") != 1 or payload.get("research_only") is not True:
        raise ValueError("Expected a version 1 SimLab research capture.")
    return payload, sha256(raw).hexdigest()


def load_targets(offers: dict) -> list[NBATarget]:
    targets = []
    for row in offers["records"]:
        if row["kind"] != "offer":
            raise ValueError("Expected matched offer records.")
        targets.append(NBATarget(
            player_id=row["espn_player_id"], game_id=row["espn_game_id"], market=row["market"],
            forecast_at=datetime.fromisoformat(row["captured_at"]),
            game_start=datetime.fromisoformat(row["game_start"]), line=row["line"],
            snapshot_id=row.get("snapshot_id", ""),
            opponent=row.get("opponent") or "",
        ))
    return targets


def load_observations(finals: list[dict]) -> list[NBAObservation]:
    observations = []
    for row in finals:
        if row["kind"] != "final" or row["source"] != "espn":
            raise ValueError("Expected frozen ESPN final records.")
        observations.append(NBAObservation(
            player_id=row["player_id"], game_id=row["game_id"], market=row["market"],
            game_start=datetime.fromisoformat(row["game_start"]),
            available_at=datetime.fromisoformat(row["available_at"]), value=row["value"],
            verified=True, minutes=row.get("minutes"), usage_pct=row.get("box_score_usage_pct"),
            opponent=row.get("opponent") or "",
            season_type=row.get("season_type") or "",
        ))
    return observations


def score_batch(offers: dict, finals: list[dict], *, include_smoothed: bool = False) -> dict:
    targets = load_targets(offers)
    observations = load_observations(finals)
    games = Counter(target.game_id for target in targets)
    games_with_finals = {row.game_id for row in observations}
    report = evaluate_nba_baselines(observations, targets, include_smoothed=include_smoothed)
    scored_by_game = Counter(row["game_id"] for row in report["forecast_results"])
    return {"schema_version": 1, "matched_offers": len(targets),
            "unresolved_offers": len(offers["unmatched_snapshot_ids"]),
            "game_progress": [
                {"game_id": game_id, "offers": count, "scored": scored_by_game[game_id],
                 "has_final_evidence": game_id in games_with_finals}
                for game_id, count in sorted(games.items())
            ],
            **report}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offers", type=Path, required=True)
    parser.add_argument("--finals", type=Path, action="append", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--include-smoothed", action="store_true", help="Score the research-only smoothed challenger.")
    args = parser.parse_args()
    try:
        offers, offers_hash = read_capture(args.offers)
        finals = [read_capture(path) for path in args.finals]
        report = score_batch(
            offers, [row for capture, _ in finals for row in capture["records"]],
            include_smoothed=args.include_smoothed,
        )
        report["input_sha256"] = {"offers": offers_hash, "finals": [digest for _, digest in finals]}
        with args.output.open("x", encoding="utf-8") as output:
            json.dump(report, output, indent=2)
            output.write("\n")
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
        parser.exit(1, f"Could not score offers: {exc}\n")
    print(f"Recorded {len(report['scores'])} model/market scores; exclusions: {report['excluded']}.")


if __name__ == "__main__":
    main()
