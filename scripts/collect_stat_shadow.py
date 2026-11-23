"""Preview, capture, or settle one supported workload-market shadow cohort."""

import argparse
import json

from analytics.workload_shadow_report import MIN_DATES, MIN_OUTCOMES, workload_shadow_report
from repository.database import SessionLocal
from repository.models.shadow_prediction_model import ShadowPredictionModel
from repository.repositories.model_rehabilitation_repository import ModelRehabilitationRepository
from services.stat_shadow_collection import MARKETS, SHADOW_PREFIX, collect_stat_shadow


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sport", choices=MARKETS)
    parser.add_argument("--limit", type=int, default=30)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--settle", action="store_true")
    mode.add_argument("--report", action="store_true")
    args = parser.parse_args()
    if args.report:
        prefix = f"{SHADOW_PREFIX}{args.sport.lower()}/"
        model = ShadowPredictionModel
        with SessionLocal() as session:
            rows = session.query(
                model.model_version, model.status, model.predicted_at, model.game_time, model.settled_at,
                model.probability, model.actual, model.line, model.player, model.game, model.direction,
                model.outcome_source,
            ).filter(model.model_version.like(f"{prefix}%")).all()
        result = {"sport": args.sport, "stat": MARKETS[args.sport], "minimum_outcomes": MIN_OUTCOMES,
                  "minimum_dates": MIN_DATES, "versions": workload_shadow_report([dict(row._mapping) for row in rows])}
    elif args.settle:
        result = ModelRehabilitationRepository.settle_pending(
            limit=max(1, min(args.limit, 100)), model_version_prefix=f"{SHADOW_PREFIX}{args.sport.lower()}/",
        )
    else:
        result = collect_stat_shadow(args.sport, apply=args.apply, limit=args.limit)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
