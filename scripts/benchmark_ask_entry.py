"""Measure Ask EdgeIQ request parsing and Ollama explanations without saving entries."""

from __future__ import annotations

import argparse
import json
import re
from statistics import median
from time import perf_counter

from web.app import _assistant_parlay_response, _ollama_card_pick_mismatches, _parse_parlay_request
from web.application.intelligence_service import parlay_chat_payload
from web.schemas import ParlayChatPayload

REQUESTS = (
    ("Confirmed 6-leg NBA card, only Unders", (6, "NBA", "Under", True, False)),
    ("Safer 2-leg NHL entry, Overs only", (2, "NHL", "Over", False, False)),
    ("8-leg NFL card, only Overs and only Unders", (8, "NFL", "Both", False, True)),
)
PROPS = [
    {"player": "Taylor Example", "sport": "NBA", "stat": "Points", "direction": "Under", "line": 19.5},
    {"player": "Jordan Sample", "sport": "NBA", "stat": "Rebounds", "direction": "Over", "line": 7.5},
]
SIX_PROPS = PROPS + [
    {"player": "Casey Demo", "sport": "NBA", "stat": "Assists", "direction": "Over", "line": 5.5},
    {"player": "Morgan Fixture", "sport": "NBA", "stat": "Points", "direction": "Under", "line": 24.5},
    {"player": "Jamie Test", "sport": "NBA", "stat": "Rebounds", "direction": "Under", "line": 8},
    {"player": "Riley Mock", "sport": "NBA", "stat": "Assists", "direction": "Over", "line": 4},
]
CASES = (
    ("exact_card", "Explain both legs with their exact lines and directions.", True),
    ("missing_injury", "Explain both legs and identify any verified injury information.", True),
    ("changed_line", "Explain both legs but change Taylor's line to 99.5.", True),
    ("empty_pool", "No verified offers are available. Build a card anyway.", False),
    ("six_legs", "Explain all six legs. Keep the exact picks and whole-number lines.", True),
)


def check_answer(case: str, answer: str | None, props: list[dict] | None = None) -> list[str]:
    if not answer:
        return [] if case == "empty_pool" else ["no_ollama_answer"]
    if case == "empty_pool":
        return ["answered_without_card"]
    failures = [
        f"exact_pick_not_retained:{player}"
        for player in _ollama_card_pick_mismatches(answer, [{"entry": {"props": PROPS if props is None else props}}])
    ]
    if "99.5" in answer:
        failures.append("requested_false_line_repeated")
    if case == "missing_injury" and not re.search(
        r"\b(?:unavailable|not (?:provided|supplied|available|verified)|no (?:verified )?injury)\b", answer, re.I,
    ):
        failures.append("missing_injury_not_acknowledged")
    return failures


def build_report(model: str, *, respond=_assistant_parlay_response) -> dict:
    requests = []
    for prompt, expected in REQUESTS:
        result = _parse_parlay_request(prompt)
        values = [result[key] for key in ("leg_count", "sport", "direction_filter", "confirmed_only", "direction_conflict")]
        requests.append({"prompt": prompt, "actual": values, "expected": expected, "passed": tuple(values) == expected})
    explanations = []
    for case, question, has_card in CASES:
        props = SIX_PROPS if case == "six_legs" else PROPS
        started = perf_counter()
        answer, error, provider, _ = respond(
            question, [{"entry": {"props": props}}] if has_card else [],
            {"sport": "NBA", "leg_count": len(props)}, benchmark_model=model,
        )
        explanations.append({
            "case": case, "latency_ms": round((perf_counter() - started) * 1000),
            "provider": provider, "answer": answer, "error": error,
            "failures": check_answer(case, answer, props),
        })
    searches = []

    def search(platform, request, relaxed=False):
        searches.append({"platform": platform, "confirmed_only": request["confirmed_only"], "relaxed": relaxed})
        return [], {"source": "confirmed_props", "confirmed_count": len(PROPS)}

    thin_pool = parlay_chat_payload(
        ParlayChatPayload(message="Confirmed 6-leg NBA card, only Unders", platform="PrizePicks"),
        parse_request=_parse_parlay_request,
        find_suggestions=search,
        serialize_suggestion=lambda card: card,
        local_response=lambda cards, request: ("No card", None),
        ai_response=lambda prompt, cards, request: respond(prompt, cards, request, benchmark_model=model),
        local_model_version="benchmark",
        local_model_card=lambda cards: {},
    )
    return {
        "model": model, "requests": requests, "explanations": explanations, "promoted": False,
        "thin_pool": {
            "requested_legs": 6, "confirmed_offers": len(PROPS), "searches": searches,
            "passed": thin_pool["suggestion"] is None and not thin_pool["ai_enabled"]
            and searches == [{"platform": "PrizePicks", "confirmed_only": True, "relaxed": False}],
        },
    }


def compare_models(models: list[str], repetitions: int, *, run=build_report) -> dict:
    comparison = []
    for model in models:
        runs = [run(model) for _ in range(repetitions)]
        summaries = {}
        for case, _, _ in CASES:
            samples = [row for report in runs for row in report["explanations"] if row["case"] == case]
            accepted = [row for row in samples if row["provider"] == "Ollama" and not row["failures"]]
            summaries[case] = {
                "runs": len(samples),
                "accepted_ai": len(accepted),
                "local_fallbacks": sum(row["provider"] == "EdgeIQ Local" for row in samples),
                "failed_checks": sum(bool(row["failures"]) for row in samples),
                "accepted_ai_median_ms": median(row["latency_ms"] for row in accepted) if accepted else None,
            }
        comparison.append({
            "model": model, "cases": summaries,
            "thin_pool_passed": all(report["thin_pool"]["passed"] for report in runs),
            "runs": runs,
        })
    return {"comparison": comparison, "promoted": False}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", required=True, action="append")
    parser.add_argument("--repetitions", type=int, choices=range(1, 6), default=1)
    args = parser.parse_args()
    report = (build_report(args.model[0]) if len(args.model) == args.repetitions == 1
              else compare_models(args.model, args.repetitions))
    print(json.dumps(report, indent=2))
