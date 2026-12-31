"""Offline, paired calibration replay. No production forecast or entry updates."""

from collections import Counter, defaultdict
from datetime import UTC, datetime
from math import exp, isfinite, log, prod
from statistics import fmean
from types import MappingProxyType
from zoneinfo import ZoneInfo

from analytics.pickem_payouts import correlated_win_count_distribution
from services.offer_snapshot import parsed_utc

FROZEN_CUTOFF = datetime(2026, 12, 25, tzinfo=UTC)
FROZEN_OFFSETS = MappingProxyType({"NBA": -0.10455930033813843, "NFL": -0.2632985791579756})


def _time(value):
    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
    return parsed_utc(value)


def _eligible(row):
    if (row["sport"] not in {"NBA", "NFL"} or row["legacy_quarantined"]
            or row["line_offer_type"] != "standard" or row["outcome_source"] != "espn"
            or row["outcome"] not in {"Win", "Loss"} or row["direction"] not in {"Over", "Under"}
            or row["status"] != "Settled" or not row["independent_market_key"]
            or not row["game"] or not row["model_version"] or row["actual"] is None):
        return False
    if not all(isfinite(row[k]) for k in ("actual", "line", "probability")) or not 0 < row["probability"] < 100:
        return False
    start, final = _time(row["game_time"]), _time(row["settled_at"])
    timestamps = [_time(row[k]) for k in ("predicted_at", "feature_as_of", "placed_at")]
    if not start or not final or final <= start or not all(t and t < start for t in timestamps):
        return False
    actual, line = row["actual"], row["line"]
    hit = actual > line if row["direction"] == "Over" else actual < line
    return actual != line and hit == (row["outcome"] == "Win")


def _probability(row, offset=0.0):
    p = row["probability"] / 100
    return 1 / (1 + exp(-log(p / (1 - p)) - offset))


def _fit(rows):
    # One monotone log-odds shift per league, shrunk by 20 neutral pseudo-observations.
    low, high = -5.0, 5.0
    wins = sum(r["outcome"] == "Win" for r in rows)
    for _ in range(45):
        shift = (low + high) / 2
        expected = sum(_probability(r, shift) for r in rows) + 20 / (1 + exp(-shift))
        if expected > wins + 10:
            high = shift
        else:
            low = shift
    return (low + high) / 2


def _summary(pairs):
    if not pairs:
        return {"n": 0}
    result = {"n": len(pairs), "hits": sum(y for _, _, y in pairs)}
    result["actual_pct"] = round(100 * result["hits"] / len(pairs), 2)
    for i, name in enumerate(("baseline", "challenger")):
        result[name + "_pct"] = round(100 * fmean(row[i] for row in pairs), 2)
        result[name + "_brier"] = round(fmean((row[i] - row[2]) ** 2 for row in pairs), 5)
    return result


def _card_probability(probs, matrix):
    if matrix and len(matrix) == len(probs) and all(len(row) == len(probs) for row in matrix):
        return correlated_win_count_distribution(probs, matrix)[len(probs)]
    return prod(probs)


def evaluate(rows, cutoff, *, retrospective=False, frozen_offsets=None):
    """Train on one side of a fixed cutoff, then score only later, complete cards."""
    grouped = defaultdict(list)
    train, test = {}, {}
    for row in sorted(rows, key=lambda r: (str(r["placed_at"]), r["id"])):
        grouped[row["entry_id"]].append(row)
        if not _eligible(row):
            continue
        key = row["independent_market_key"]
        settled = _time(row["card_settled"] if retrospective else row["settled_at"])
        if settled and _time(row["game_time"]) < settled < cutoff:
            train.setdefault(key, row)
        elif min(_time(row[k]) for k in ("placed_at", "predicted_at", "feature_as_of")) >= cutoff:
            test.setdefault(key, row)
    for key in train.keys() & test.keys():
        del test[key]
    offsets, props = {}, {}
    for sport in ("NBA", "NFL"):
        fit = [r for r in train.values() if r["sport"] == sport]
        if frozen_offsets is not None:
            if sport not in frozen_offsets:
                continue
            offsets[sport] = frozen_offsets[sport]
        elif len(fit) < 20:
            continue
        else:
            offsets[sport] = _fit(fit)
        pairs = [(_probability(r), _probability(r, offsets[sport]), r["outcome"] == "Win")
                 for r in test.values() if r["sport"] == sport]
        props[sport] = {"training": len(fit) if frozen_offsets is None else None,
                        "shift": offsets[sport], **_summary(pairs)}
    versions = defaultdict(list)
    slates = defaultdict(list)
    for row in test.values():
        sport = row["sport"]
        if sport not in offsets:
            continue
        pair = (_probability(row), _probability(row, offsets[sport]), row["outcome"] == "Win")
        versions[f"{sport} · {row['model_version']}"].append(pair)
        day = _time(row["game_time"]).astimezone(ZoneInfo("America/New_York")).date()
        slates[f"{sport} · {day}"].append(pair)
    cards = defaultdict(list)
    version_cards = defaultdict(lambda: defaultdict(list))
    seen = set()
    methods = Counter()
    for group in grouped.values():
        group.sort(key=lambda r: r["entry_prop_id"])
        keys = tuple(sorted(r["independent_market_key"] for r in group))
        if (len(group) < 2 or len(set(keys)) != len(group) or keys in seen
                or len(group) != group[0]["card_size"] or len({r["sport"] for r in group}) != 1
                or any(r["sport"] not in offsets or r["independent_market_key"] not in test
                       or not _eligible(r) or min(_time(r[k]) for k in ("placed_at", "predicted_at", "feature_as_of")) < cutoff
                       for r in group)):
            continue
        seen.add(keys)
        matrix = group[0].get("matrix")
        methods["saved_matrix" if matrix else "independent"] += 1
        baseline = _card_probability([_probability(r) for r in group], matrix)
        adjusted = _card_probability([_probability(r, offsets[r["sport"]]) for r in group], matrix)
        actual = all(r["outcome"] == "Win" for r in group)
        pair = (baseline, adjusted, actual)
        cards[len(group)].append(pair)
        models = {row["model_version"] for row in group}
        version = next(iter(models)) if len(models) == 1 else "mixed"
        version_cards[f"{group[0]['sport']} · {version}"][len(group)].append(pair)
    return {"research_only": True, "cutoff": cutoff.isoformat(), "retrospective": retrospective,
            "frozen": frozen_offsets is not None,
            "by_version": {k: _summary(v) for k, v in sorted(versions.items())},
            "by_slate": {k: _summary(v) for k, v in sorted(slates.items())},
            "cards_by_version": {k: {size: _summary(v) for size, v in sorted(groups.items())}
                                 for k, groups in sorted(version_cards.items())},
            "props": props, "cards": {size: _summary(pairs) for size, pairs in sorted(cards.items())},
            "card_methods": dict(methods)}
