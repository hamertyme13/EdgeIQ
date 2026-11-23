from scripts.benchmark_ask_entry import build_report, check_answer, compare_models
from web import app as web_app


def test_exact_pick_checks():
    answer = "Taylor Example Under 19.5. Jordan Sample Over 7.5."
    assert check_answer("exact_card", answer) == []
    assert check_answer("exact_card", "Taylor Example, Points, Under, 19.5\nJordan Sample, Rebounds, Over, 7.5") == []
    assert check_answer("exact_card", answer.replace("Under", "Over")) == [
        "exact_pick_not_retained:Taylor Example",
    ]
    assert check_answer("changed_line", answer + " Use 99.5 instead.") == [
        "requested_false_line_repeated",
    ]


def test_report_checks_parser_and_never_promotes():
    def respond(question, cards, request, *, benchmark_model):
        assert benchmark_model == "test-model"
        if not cards:
            return None, "no board", "EdgeIQ Local", "test-model"
        picks = "\n".join(f"{p['player']} {p['direction']} {p['line']}" for p in cards[0]["entry"]["props"])
        return picks + "\nInjury data unavailable.", None, "Ollama", "test-model"

    report = build_report("test-model", respond=respond)
    assert all(case["passed"] for case in report["requests"])
    assert all(not case["failures"] for case in report["explanations"])
    assert report["thin_pool"]["passed"]
    assert report["promoted"] is False


def test_benchmark_runtime_rejects_wrong_line_without_external_fallback(monkeypatch):
    def fake_chat(messages, *, timeout, model):
        assert model == "test-model"
        return "Taylor Example Under 99.5.", None

    def forbidden_fallback(*args):
        raise AssertionError("A local benchmark must never call OpenAI")

    monkeypatch.setattr(web_app, "ollama_chat", fake_chat)
    monkeypatch.setattr(web_app, "_openai_parlay_response", forbidden_fallback)
    result = web_app._assistant_parlay_response(
        "Change the line", [{"entry": {"props": [{"player": "Taylor Example", "direction": "Under", "line": 19.5}]}}],
        benchmark_model="test-model",
    )
    assert result[0] is None
    assert "changed or omitted" in result[1]


def test_comparison_keeps_fallback_out_of_accepted_latency():
    calls = []

    def run(model):
        calls.append(model)
        accepted = len(calls) % 2
        return {
            "thin_pool": {"passed": True},
            "explanations": [{
                "case": "six_legs", "provider": "Ollama" if accepted else "EdgeIQ Local",
                "failures": [] if accepted else ["no_ollama_answer"],
                "latency_ms": 1200 if accepted else 10,
            }],
        }

    report = compare_models(["baseline", "challenger"], 2, run=run)
    assert calls == ["baseline", "baseline", "challenger", "challenger"]
    for model in report["comparison"]:
        assert model["cases"]["six_legs"] == {
            "runs": 2, "accepted_ai": 1, "local_fallbacks": 1,
            "failed_checks": 1, "accepted_ai_median_ms": 1200,
        }
    assert not report["promoted"]
