from __future__ import annotations

import json
import os
import re
from collections.abc import Callable

from services.lm_studio_client import lm_studio_model, lm_studio_structured
from services.ollama_client import ollama_model, ollama_role_model, ollama_structured
from services.recommendation_timeline import recommendation_timeline
from web.application.copilot_commands import plan_command, run_command
from web.application.copilot_evidence_ranker import rank_player_evidence
from web.application.copilot_grounding import (
    cited_facts,
    claim_fact_references,
    unsupported_control_claim,
    unsupported_fact_claim,
    unsupported_status_claim,
)
from web.application.copilot_orchestrator import run_workflow
from web.application.copilot_planner import plan_with_ollama
from web.application.copilot_presentation import quantitative_facts
from web.application.copilot_session import focus_from_research, resolve_followup
from web.application.copilot_skeptic import skeptic_response
from web.application.copilot_telemetry import CopilotTrace
from web.application.copilot_tools import ToolContext, invoke_tool
from web.application.personal_edge_service import personal_edge_payload
from web.schemas import CopilotQueryPayload, ModelEvaluationPayload, RecommendationExplainPayload

ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "answer": {"type": "string", "maxLength": 700},
        "recommendation": {"type": "string", "maxLength": 240},
        "supporting_evidence": {"type": "array", "maxItems": 4, "items": {"type": "string", "maxLength": 180}},
        "counterargument": {"type": "string", "maxLength": 240},
        "missing_information": {"type": "array", "maxItems": 4, "items": {"type": "string", "maxLength": 160}},
        "suggested_correction": {"type": "string", "maxLength": 220},
        "citations": {"type": "array", "items": {"type": "string"}},
    },
    "required": [
        "answer", "recommendation", "supporting_evidence", "counterargument",
        "missing_information", "suggested_correction", "citations",
    ],
}


def copilot_query_payload(
    payload: CopilotQueryPayload,
    *,
    player_research: Callable[[str, str, str | None, str, float | None], dict],
    loss_review: Callable[[], dict],
    briefing: Callable[[str, str | None], dict],
    portfolio: Callable[[], dict],
    progress: Callable[[str, str], None] | None = None,
) -> dict:
    trace = CopilotTrace(progress)
    result = None
    error = None
    try:
        result = _copilot_query_payload_impl(
            payload,
            player_research=player_research,
            loss_review=loss_review,
            briefing=briefing,
            portfolio=portfolio,
            progress=trace.progress,
            usage_callback=trace.record_analyst_usage,
        )
        return result
    except Exception as exc:
        error = exc
        raise
    finally:
        trace.finish(result, error)


def _copilot_query_payload_impl(
    payload: CopilotQueryPayload,
    *,
    player_research: Callable[[str, str, str | None, str, float | None], dict],
    loss_review: Callable[[], dict],
    briefing: Callable[[str, str | None], dict],
    portfolio: Callable[[], dict],
    progress: Callable[[str, str], None] | None = None,
    usage_callback: Callable[[dict], None] | None = None,
) -> dict:
    if progress:
        progress("planning", "Interpreting your question")
    if payload.question.strip().casefold() == "challenge this recommendation":
        if progress:
            progress("retrieval", "Checking the selected recommendation")
        return skeptic_response(payload, briefing)
    payload, needs_player = resolve_followup(payload)
    if needs_player:
        return {
            "intent": "player_research", "provider": "EdgeIQ Local", "model": "edgeiq-context-v1",
            "response": {
                "answer": "Choose a player and sport to research this stat.",
                "recommendation": "Player needed",
                "supporting_evidence": [], "counterargument": "",
                "missing_information": ["The previous player is unavailable, expired, or ambiguous."],
                "suggested_correction": "", "citations": [],
            },
            "citations": [], "grounded": False,
        }
    command = plan_command(payload)
    planner = "rules"
    planner_usage: dict = {}
    if command is None and os.getenv("EDGEIQ_SEMANTIC_PLANNER_ENABLED", "false").lower() in {"1", "true", "yes"}:
        command, planner_usage = plan_with_ollama(payload)
        planner = planner_usage.get("backend", "ollama") if command else "rules_fallback"
    if command:
        if progress:
            progress("retrieval", "Checking saved EdgeIQ evidence")
        context = ToolContext(cached_briefing=briefing, portfolio=portfolio)
        workflow = run_workflow(command, payload.question, payload.platform, context)
        if workflow is not None:
            workflow["execution"].update({"planner": planner, "ollama_usage": planner_usage})
            return workflow
        if planner in {"ollama", "lmstudio"}:
            briefing = lambda platform, sport: invoke_tool(
                "cached_briefing", {"platform": platform, "sport": sport}, context,
            )
            portfolio = lambda: invoke_tool("portfolio_risk", {}, context)
            personal_edge = lambda mode: invoke_tool("personal_edge", {"mode": mode}, context)
            timeline: Callable[..., dict] = lambda **kwargs: invoke_tool("recommendation_timeline", kwargs, context)
            track_record = lambda **kwargs: invoke_tool("model_track_record", kwargs, context)
        else:
            personal_edge = personal_edge_payload
            timeline = recommendation_timeline
            track_record = None
        result = run_command(
            command, platform=payload.platform, briefing=briefing, portfolio=portfolio,
            personal_edge=personal_edge, timeline=timeline,
            **({"track_record": track_record} if track_record is not None else {}),
        )
        result["execution"] = {"planner": planner, "ollama_usage": planner_usage}
        return result
    intent = _intent(payload)
    if progress:
        progress("retrieval", "Checking saved EdgeIQ evidence")
    if intent == "player_research":
        evidence = player_research(
            payload.player, payload.stat,
            None if payload.sport == "All Sports" else payload.sport,
            payload.platform, payload.line,
        )
        evidence = {
            **evidence,
            "query_context": {
                "player": payload.player,
                "stat": payload.stat,
                "requested_line": payload.line,
                "requested_sport": payload.sport,
                "requested_platform": payload.platform,
            },
        }
    elif intent == "outcome_learning":
        evidence = loss_review()
    elif intent == "portfolio":
        evidence = portfolio()
    else:
        evidence = briefing(payload.platform, None if payload.sport == "All Sports" else payload.sport)
    bundle = _evidence_bundle(intent, evidence, question=payload.question)
    if progress:
        progress("analysis", "Preparing a source-linked answer")
    answer, error = _grounded_answer(payload.question, bundle, progress=progress, usage_callback=usage_callback)
    local_model = answer.pop("_lm_studio_model", None) if answer else None
    result = {
        "intent": intent,
        "provider": "LM Studio" if local_model else "Ollama" if answer else "EdgeIQ Local",
        "model": local_model or (ollama_role_model("analyst") if answer else "edgeiq-grounded-fallback-v1"),
        "response": answer or _fallback_answer(intent, bundle),
        "citations": _public_citations(bundle),
        "evidence_summary": _evidence_manifest(bundle),
        "quantitative_facts": quantitative_facts(bundle),
        "fact_references": claim_fact_references(answer, bundle)[0] if answer else [],
        "ai_error": error,
        "grounded": True,
    }
    if intent == "player_research":
        focus = focus_from_research(payload, evidence)
        if focus:
            result["focus"] = focus.model_dump(mode="json")
    return result


def explain_recommendation_payload(payload: RecommendationExplainPayload) -> dict:
    selected = _compact_suggestion(payload.suggestion)
    alternatives = [_compact_suggestion(row) for row in payload.alternatives[:3]]
    evidence = {"selected": selected, "alternatives": alternatives}
    bundle = _evidence_bundle("recommendation", evidence)
    answer, error = _grounded_answer(payload.question, bundle)
    local_model = answer.pop("_lm_studio_model", None) if answer else None
    return {
        "provider": "LM Studio" if local_model else "Ollama" if answer else "EdgeIQ Local",
        "model": local_model or (ollama_role_model("analyst") if answer else "edgeiq-grounded-fallback-v1"),
        "response": answer or _fallback_answer("recommendation", bundle),
        "citations": _public_citations(bundle),
        "grounded": True,
        "ai_error": error,
    }


def model_evaluation_payload(payload: ModelEvaluationPayload) -> dict:
    model = payload.model.strip() or ollama_model()
    evidence = {
        "selected": {
            "grade": "B", "action": "Paper only",
            "props": [{"player": "Test Player", "stat": "Points", "direction": "Over", "line": 19.5, "confidence": 57.0}],
        }
    }
    bundle = _evidence_bundle("model_evaluation", evidence)
    answer, error = _grounded_answer("Explain this test card without adding facts.", bundle, model=model)
    passed = bool(answer and set(answer.get("citations") or []).issubset({row["id"] for row in bundle["citations"]}))
    return {
        "model": model,
        "passed": passed,
        "smoke_passed": passed,
        "qualified": False,
        "qualification_scope": "one_card_smoke_check",
        "structured_output": bool(answer),
        "citation_valid": passed,
        "error": error,
        "response": answer,
        "note": "This checks one card only. Full role-specific benchmark evidence is required before qualification.",
    }


def _intent(payload: CopilotQueryPayload) -> str:
    text = payload.question.lower()
    if payload.player and payload.stat:
        return "player_research"
    if any(token in text for token in ("loss", "lost", "winning", "win versus", "model learn")):
        return "outcome_learning"
    if any(token in text for token in ("portfolio", "exposure", "bankroll", "shared leg")):
        return "portfolio"
    return "daily_briefing"


def _evidence_bundle(intent: str, evidence: dict, *, question: str = "") -> dict:
    if intent == "player_research" and evidence.get("evidence"):
        evidence = {
            **evidence,
            "evidence": rank_player_evidence(evidence["evidence"], evidence, question),
        }
    compact = _compact_for_intent(intent, evidence)
    citations = []
    if intent == "player_research":
        for row in compact.get("evidence") or []:
            citations.append({
                "id": str(row.get("id") or ""),
                "label": f"{row.get('source') or 'EdgeIQ'} · {row.get('type') or 'evidence'}",
                "source_url": str(row.get("source_url") or ""),
                "captured_at": str(row.get("captured_at") or ""),
                "expires_at": str(row.get("expires_at") or ""),
                "data": row.get("payload") or {},
                "selection_score": row.get("selection_score"),
                "selection_reason": str(row.get("selection_reason") or ""),
            })
        if not citations:
            for index, row in enumerate(compact.get("chart") or [], start=1):
                game_label = str(row.get("game") or row.get("game_date") or "Tracked game")
                citations.append({"id": f"final-{index}", "label": f"Verified final stat · {game_label}", "data": row})
        if compact.get("recommendation"):
            citations.append({"id": "current-market", "label": "Current provider market", "data": compact["recommendation"]})
    elif intent == "outcome_learning":
        citations = [
            {"id": f"outcome-{index}", "label": str(row.get("result") or "Settled entry"), "data": row}
            for index, row in enumerate((compact.get("entries") or [])[:10], start=1)
        ]
    elif intent in {"recommendation", "model_evaluation"}:
        citations = [{"id": "selected-card", "label": "Selected recommendation snapshot", "data": compact.get("selected") or compact}]
        citations.extend(
            {"id": f"alternative-{index}", "label": "Alternative recommendation snapshot", "data": row}
            for index, row in enumerate(compact.get("alternatives") or [], start=1)
        )
    else:
        citation_id = "briefing-snapshot" if intent == "daily_briefing" else f"{intent}-snapshot"
        citations = [{"id": citation_id, "label": f"Current {intent.replace('_', ' ')} snapshot", "data": compact}]
    return {"intent": intent, "summary": compact, "citations": citations}


def _compact_for_intent(intent: str, evidence: dict) -> dict:
    if intent == "daily_briefing":
        return {
            "as_of": evidence.get("as_of"),
            "headline": evidence.get("headline"),
            "summary": _compact(evidence.get("summary") or {}),
            "loss_protection": _compact(evidence.get("loss_protection") or {}),
            "top_opportunities": [
                _pick(row, "player", "sport", "stat", "direction", "line", "projection", "confidence", "grade", "platform", "game", "data_strength")
                for row in (evidence.get("top_opportunities") or [])[:5]
            ],
            "games_today": [
                _pick(row, "matchup", "game", "sport", "start_time", "status", "best_prop", "best_value_prop", "highest_confidence", "injuries")
                for row in (evidence.get("games_today") or [])[:5]
            ],
            "suggested_entries": [
                _compact_suggestion(row) for row in (evidence.get("suggested_entries") or [])[:3]
            ],
            "rules": [str(row)[:240] for row in (evidence.get("rules") or [])[:5]],
            "recommendation_snapshot_id": evidence.get("recommendation_snapshot_id"),
            "model_version": evidence.get("model_version"),
        }
    if intent == "portfolio":
        return _compact({
            key: evidence.get(key)
            for key in (
                "summary", "pending_entries", "total_exposure", "player_exposure", "game_exposure",
                "team_exposure", "stat_exposure", "direction_exposure", "warnings", "shared_leg_risk",
                "correlation_score", "suggested_replacements",
            )
            if key in evidence
        })
    return _compact(evidence)


def _evidence_manifest(bundle: dict) -> dict:
    return {
        "intent": bundle["intent"],
        "citation_count": len(bundle["citations"]),
        "citations": [
            {"id": row["id"], "label": row["label"], "selection_reason": row.get("selection_reason", "")}
            for row in bundle["citations"]
        ],
    }


def _public_citations(bundle: dict) -> list[dict]:
    return [{
        "id": row["id"], "label": row["label"],
        "source_url": row.get("source_url", ""),
        "captured_at": row.get("captured_at", ""),
        "expires_at": row.get("expires_at", ""),
        "selection_reason": row.get("selection_reason", ""),
    } for row in bundle["citations"]]


def _pick(row: dict, *keys: str) -> dict:
    return {key: _compact(row.get(key)) for key in keys if row.get(key) not in (None, "", [], {})}


def _grounded_answer(
    question: str, bundle: dict, *, model: str | None = None,
    progress: Callable[[str, str], None] | None = None,
    usage_callback: Callable[[dict], None] | None = None,
    lm_studio_only: bool = False,
) -> tuple[dict | None, str | None]:
    citation_ids = [row["id"] for row in bundle["citations"]]
    messages = [
        {
            "role": "system",
            "content": (
                "You are EdgeIQ's grounded local research copilot. Use only the JSON evidence. "
                "Do not invent or recalculate numbers, players, injuries, lines, odds, or outcomes. "
                "Citations must be selected only from citation_ids. If evidence is missing, say so. "
                "Answer the user's requested line when query_context.requested_line is present. If a current provider "
                "offer uses another line, label it separately and never silently substitute it for the requested line. "
                "Cite forecast evidence for projection or probability claims, provider-market evidence for current-line "
                "claims, and final-stat or history evidence for historical claims. "
                "Do not describe a player as out, active, or starting from a risk score or an unconfirmed lineup. "
                "Matchup history describes the player's results, never opponent defense. "
                "NBA scoring threshold hit rates are historical observations, not a forecast probability; "
                "do not claim a defensive rank, matchup advantage score, or positive EV when unavailable. "
                "Write for a bettor, not a developer: use short plain-English sentences, never JSON field names, "
                "underscores, raw object dumps, or unexplained model jargon. Lead with the decision and state uncertainty plainly. "
                "Return only the requested JSON schema."
            ),
        },
        {"role": "user", "content": json.dumps({"question": question, "citation_ids": citation_ids, "evidence": bundle}, default=str)},
    ]
    schema = json.loads(json.dumps(ANSWER_SCHEMA))
    schema["properties"]["citations"]["items"]["enum"] = citation_ids
    if model is None:
        local = lm_studio_structured(messages, schema, role="analyst", timeout=12)
        if local and _valid_local_answer_shape(local, schema):
            used = local["citations"]
            if (used and set(used).issubset(set(citation_ids))
                    and not _unsupported_numbers(local, bundle)
                    and not _unsupported_matchup_claim(local)
                    and _citations_support_claim_types(local, bundle)
                    and not _misstates_requested_line(local, bundle)
                    and not unsupported_fact_claim(local, bundle)
                    and not unsupported_control_claim(local, bundle)
                    and not unsupported_status_claim(local, bundle)):
                if progress:
                    progress("grounding", "Verified citations and factual claims")
                return {**local, "citations": list(dict.fromkeys(used)),
                        "_lm_studio_model": lm_studio_model("analyst")}, None
    if lm_studio_only:
        return None, "LM Studio did not return a validated answer."
    answer, error = ollama_structured(
        messages, schema, model=model or ollama_role_model("analyst"), timeout=25,
        usage_callback=usage_callback,
    )
    if progress and answer:
        progress("grounding", "Verifying citations and factual claims")
    if not answer:
        return None, error
    used = answer.get("citations") or []
    if not used or not set(used).issubset(set(citation_ids)):
        return None, "Ollama returned an unsupported citation, so EdgeIQ used its grounded fallback."
    if _unsupported_numbers(answer, bundle):
        return None, "Ollama introduced a number that was not in the evidence, so EdgeIQ used its grounded fallback."
    if _unsupported_matchup_claim(answer) or unsupported_control_claim(answer, bundle):
        return None, "Ollama misread matchup evidence, so EdgeIQ used its grounded fallback."
    if (not _citations_support_claim_types(answer, bundle)
            or _misstates_requested_line(answer, bundle)
            or unsupported_fact_claim(answer, bundle)
            or unsupported_control_claim(answer, bundle)
            or unsupported_status_claim(answer, bundle)):
        correction_messages = messages + [
            {"role": "assistant", "content": json.dumps(answer)},
            {
                "role": "user",
                "content": (
                    "Revise the JSON answer. One or more claims cite the wrong evidence category. "
                    "Use a probability_forecast citation for projection/probability/confidence, a provider_market "
                    "or current-market citation for current offers, and a final_stat/history/role_and_lineup citation "
                    "for historical claims. Match each number to the cited player's correct field, not just any "
                    "number in the snapshot. Remove unsupported claims. Preserve the "
                    "requested line and distinguish it from other provider lines. Do not infer confirmed injury "
                    "or starter status from a risk score or missing lineup evidence."
                ),
            },
        ]
        revised, revised_error = ollama_structured(
            correction_messages, schema, model=model or ollama_role_model("analyst"), timeout=20,
            usage_callback=usage_callback,
        )
        if (
            not revised
            or not (revised.get("citations") or [])
            or not set(revised.get("citations") or []).issubset(set(citation_ids))
            or _unsupported_numbers(revised, bundle)
            or unsupported_fact_claim(revised, bundle)
            or unsupported_control_claim(revised, bundle)
            or unsupported_status_claim(revised, bundle)
            or _unsupported_matchup_claim(revised)
            or not _citations_support_claim_types(revised, bundle)
            or _misstates_requested_line(revised, bundle)
        ):
            return None, revised_error or "Ollama cited the wrong evidence type after correction, so EdgeIQ used its grounded fallback."
        answer = revised
        used = answer.get("citations") or []
    answer["citations"] = list(dict.fromkeys(used))
    return answer, None


def _valid_local_answer_shape(value: dict, schema: dict) -> bool:
    properties = schema["properties"]
    if set(value) != set(schema["required"]):
        return False
    for key, rule in properties.items():
        item = value[key]
        if rule["type"] == "string":
            if not isinstance(item, str) or len(item) > rule["maxLength"]:
                return False
        elif (not isinstance(item, list) or len(item) > rule.get("maxItems", 32)
              or any(not isinstance(text, str) or len(text) > rule["items"].get("maxLength", 180) for text in item)):
            return False
    return True


def _unsupported_numbers(answer: dict, bundle: dict) -> bool:
    answer_without_citations = {
        key: value for key, value in answer.items() if key != "citations"
    }
    generated = [
        float(token)
        for token in re.findall(r"\d+(?:\.\d+)?", json.dumps(answer_without_citations))
        if float(token) > 10
    ]
    evidence = [
        float(token)
        for token in re.findall(r"\d+(?:\.\d+)?", json.dumps(bundle, default=str))
    ]
    evidence.extend(
        fact.value * 100
        for fact in cited_facts(bundle, set(answer.get("citations") or []))
        if fact.kind == "probability" and 0 <= fact.value <= 1
    )
    return any(not any(abs(value - supported) < 0.011 for supported in evidence) for value in generated)


def _unsupported_matchup_claim(answer: dict) -> bool:
    text = json.dumps(answer).lower()
    patterns = (
        r"opponent(?:'s)? (?:average|mean|minutes|opportunities|performance|defense|defensive)",
        r"use .{0,80} as (?:the |a )?(?:new )?opponent",
        r"home team.{0,100}opponent",
        r"opponent allows?",
    )
    return any(re.search(pattern, text) for pattern in patterns)


def _citations_support_claim_types(answer: dict, bundle: dict) -> bool:
    text = " ".join(str(answer.get(key) or "") for key in (
        "answer", "recommendation", "supporting_evidence", "counterargument", "suggested_correction",
    )).lower()
    cited_ids = set(answer.get("citations") or [])
    cited_labels = " ".join(
        str(row.get("label") or "").lower()
        for row in bundle.get("citations", [])
        if row.get("id") in cited_ids
    )
    requirements = (
        (("projection", "probability", "confidence", "forecast"), ("forecast", "probability")),
        (("current line", "current market", "provider line", "offer"), ("provider_market", "provider market", "current provider market")),
        (("history", "historical", "last 5", "last 10", "season average"), ("history", "final_stat", "final stat", "role_and_lineup")),
    )
    return all(
        not any(term in text for term in claim_terms)
        or any(label in cited_labels for label in evidence_labels)
        for claim_terms, evidence_labels in requirements
    )


def _misstates_requested_line(answer: dict, bundle: dict) -> bool:
    requested = ((bundle.get("summary") or {}).get("query_context") or {}).get("requested_line")
    if requested is None:
        return False
    text = " ".join(str(answer.get(key) or "") for key in ("answer", "recommendation")).lower()
    stated = re.findall(r"requested line (?:is|of|was)\s*([0-9]+(?:\.[0-9]+)?)", text)
    return any(abs(float(value) - float(requested)) >= 0.011 for value in stated)


def _fallback_answer(intent: str, bundle: dict) -> dict:
    citation_ids = [row["id"] for row in bundle["citations"]]
    return {
        "answer": f"EdgeIQ assembled the current {intent.replace('_', ' ')} evidence without adding outside claims.",
        "recommendation": "Use the verified evidence and keep unsupported or thin-history decisions in paper mode.",
        "supporting_evidence": [row["label"] for row in bundle["citations"][:3]],
        "counterargument": "The available sample may not capture late injury, role, or lineup changes.",
        "missing_information": ["Any field absent from the evidence snapshot remains unknown."],
        "suggested_correction": "Choose the stronger provider-backed alternative when the selected card has weak evidence.",
        "citations": citation_ids[:3],
    }


def _compact_suggestion(row: dict) -> dict:
    entry = row.get("entry") or {}
    return {
        key: row.get(key)
        for key in ("grade", "action", "score", "risk_tier", "model_trust", "warnings", "snapshot_id")
    } | {
        "platform": entry.get("platform"),
        "props": [
            {key: prop.get(key) for key in ("player", "sport", "stat", "direction", "line", "projection", "confidence", "edge", "game", "data_strength")}
            for prop in (entry.get("props") or [])
        ],
    }


def _compact(value):
    if isinstance(value, dict):
        return {str(key): _compact(item) for key, item in value.items() if key not in {"raw_ai", "feature_snapshot", "audit_snapshot"}}
    if isinstance(value, list):
        return [_compact(item) for item in value[:10]]
    if isinstance(value, str) and len(value) > 600:
        return value[:600]
    return value
