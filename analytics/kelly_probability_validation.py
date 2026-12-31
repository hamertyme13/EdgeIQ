"""Offline holdout scoring for one provider, format, and model version."""

import json
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from math import isclose, isfinite, log

from utils.entity_normalization import canonical_person_key


def capture_power_play_shadow(
    props: list[dict], payout: dict, *, platform: str, payout_type: str,
    captured_at: str, model_version: str,
) -> dict | None:
    """Freeze a diagnostic all-hit forecast; not a full settlement distribution."""
    if platform != "PrizePicks" or payout_type != "standard" or len(props) != 2:
        return None
    keys = []
    players = set()
    try:
        captured = datetime.fromisoformat(captured_at)
        for prop in props:
            player = canonical_person_key(prop.get("player"))
            start = datetime.fromisoformat(prop["game_time"])
            line = float(prop["line"])
            direction = str(prop["direction"]).lower()
            if (not player or player in players or not prop.get("offer_snapshot_id")
                    or prop.get("provider_offer_verified") is not True or captured >= start
                    or not isfinite(line) or line % 1 != .5
                    or direction not in {"over", "under"}):
                return None
            players.add(player)
            keys.append((str(prop["offer_snapshot_id"]), direction))
        model = float(payout["all_hit_probability"]) / 100
        baseline = float(payout["independent_all_hit_probability"]) / 100
        if not all(0 < probability < 1 for probability in (model, baseline)):
            return None
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    return {
        "schema_version": 1,
        "scope": "all_hit_on_decisive_legs_only",
        "card_key": sha256(json.dumps(sorted(keys)).encode()).hexdigest(),
        "captured_at": captured_at,
        "model_version": model_version,
        "model_all_hit": model,
        "independent_baseline_all_hit": baseline,
        "correlation_adjusted": payout.get("correlation_adjusted") is True,
        "eligible_for_live_kelly": False,
    }


@dataclass(frozen=True)
class SettlementForecast:
    card_key: str
    forecast_at: datetime
    placed_at: datetime
    settled_at: datetime
    model: dict[str, float]
    baseline: dict[str, float]
    observed: str
    settlement_verified: bool


def evaluate_holdout(
    rows: list[SettlementForecast], *, trained_through: datetime,
    outcomes: frozenset[str], minimum_samples: int = 100,
) -> dict:
    """Score a caller-supplied frozen holdout; never authorize live sizing."""
    if trained_through.utcoffset() is None or len(outcomes) < 2 or minimum_samples < 1:
        raise ValueError("Holdout requires an aware cutoff and at least two settlement outcomes.")
    keys = set()
    counts = dict.fromkeys(outcomes, 0)
    model_means = dict.fromkeys(outcomes, 0.0)
    brier = [0.0, 0.0]
    log_loss = [0.0, 0.0]
    for row in rows:
        if not row.card_key or row.card_key in keys:
            raise ValueError("Holdout card identities must be present and unique.")
        keys.add(row.card_key)
        if not row.settlement_verified or row.observed not in outcomes or any(
            stamp.utcoffset() is None for stamp in (row.forecast_at, row.placed_at, row.settled_at)
        ) or not trained_through < row.forecast_at <= row.placed_at < row.settled_at:
            raise ValueError("Holdout requires verified results and forecasts frozen after training and before placement.")
        counts[row.observed] += 1
        for index, distribution in enumerate((row.model, row.baseline)):
            if distribution.keys() != outcomes or any(
                not isfinite(p) or not 0 <= p <= 1 for p in distribution.values()
            ) or not isclose(sum(distribution.values()), 1, rel_tol=0, abs_tol=1e-9):
                raise ValueError("Each distribution must cover all outcomes and sum to one.")
            brier[index] += sum((p - int(outcome == row.observed)) ** 2 for outcome, p in distribution.items())
            log_loss[index] -= log(max(1e-15, distribution[row.observed]))
        for outcome, probability in row.model.items():
            model_means[outcome] += probability

    n = len(rows)
    return {
        "offline_only": True,
        "samples": n,
        "minimum_samples_met": n >= minimum_samples,
        "model_brier": brier[0] / n if n else None,
        "baseline_brier": brier[1] / n if n else None,
        "model_log_loss": log_loss[0] / n if n else None,
        "baseline_log_loss": log_loss[1] / n if n else None,
        "beats_baseline_on_both": bool(n and brier[0] < brier[1] and log_loss[0] < log_loss[1]),
        "outcomes": {
            outcome: {"observed_count": counts[outcome], "forecast_rate": model_means[outcome] / n if n else None,
                      "observed_rate": counts[outcome] / n if n else None}
            for outcome in sorted(outcomes)
        },
    }
