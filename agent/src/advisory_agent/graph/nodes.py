"""Knoten des Beratungsgraphen.

Orchestrierung = zielgetrieben mit Vorbedingungen: Der Router bestimmt nur das Ziel (Intent).
Der Graph stellt fehlende oder veraltete Vorbedingungen her (Profil → Prüfungen → Empfehlung),
verwendet frische Ergebnisse wieder und invalidiert sie bei Profiländerung. Die Reihenfolge
F01 → F02 → F03 ist eine fachliche Abhängigkeit (MiFID II), keine Entscheidung des Modells.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.func import task
from langgraph.runtime import Runtime
from langgraph.types import Command, Send, interrupt

from advisory_agent import tracing
from advisory_agent.core_client import CoreError
from advisory_agent.graph.conversation import conversation_prompt, follow_up_products
from advisory_agent.graph.events import NODE_META, audit, emit, node_label, step
from advisory_agent.graph.assessment import ASSESSMENT_STEPS
from advisory_agent.graph.state import AdvisoryState, AgentContext, AssessTask
from advisory_agent.guards import inspect_input, references_other_customer
from advisory_agent.i18n import decimal, eur, lang_of, tr
from advisory_agent.llm import (
    ExtractionResult,
    LLMGateway,
    RouterDecision,
    is_assessment_request,
    is_greeting,
    is_recommendation_request,
    keyword_route,
    parse_paragraphs,
    parse_structured,
    regex_extract,
    task_prompt,
)

log = logging.getLogger(__name__)
R = Runtime[AgentContext]
MAX_EXPLANATION_ATTEMPTS = 2
MIN_CONFIDENCE = 0.6


def _last_human(state: AdvisoryState) -> HumanMessage | None:
    return next((m for m in reversed(state.get("messages") or []) if isinstance(m, HumanMessage)), None)


def _profile_summary(p: dict[str, Any]) -> dict[str, Any]:
    pref = p.get("sustainability_pref") or {}
    return {"version": p["version"], "client_category": p.get("client_category"),
            "risk_class": p.get("risk_class"), "horizon_years": p.get("horizon_years"),
            "loss_capacity_eur": p.get("loss_capacity_eur"), "objectives": p.get("objectives"),
            "knowledge": p.get("knowledge"), "knowledge_level": p.get("knowledge_level"),
            "sustainability_min_share_pct": pref.get("min_share_pct") if pref.get("has_preference") else None,
            "confirmed_at": p.get("confirmed_at"), "source": p.get("source"), "remarks": p.get("remarks", [])}


def _assessment_summary(a: dict[str, Any]) -> dict[str, Any]:
    return {"id": a["id"], "product_id": a["product_id"], "product_name": a["product_name"], "status": a["status"],
            "profile_version": a["profile_version"], "amount_eur": a.get("amount_eur"),
            "criteria": [{k: c[k] for k in ("rule_id", "criterion", "outcome", "detail", "reference")}
                         for c in a["criteria"]]}


def _rec_summary(r: dict[str, Any]) -> dict[str, Any]:
    return {"id": r["id"], "status": r["status"], "profile_version": r["profile_version"],
            "planned_amount_eur": r.get("planned_amount_eur"), "requested_themes": r["requested_themes"],
            "candidates": [{"rank": c["rank"], "product_id": c["product_id"], "product_name": c["product_name"],
                            "fit": c["fit"]} for c in r["candidates"]],
            "excluded": [{"product_id": e["product_id"], "product_name": e["product_name"],
                          "rules": [f"{x['rule_id']} {x['criterion']} ({x['detail']})" for x in e["failed_rules"]]}
                         for e in r["excluded"]],
            "review_required": [{"product_id": x["product_id"], "product_name": x["product_name"],
                                 "reason": x["reason"]} for x in r["review_required"]],
            "has_explanation": r.get("explanation") is not None}


# =========================================================================== Eingang und Routing


@step("ingest_message")
async def ingest_message(state: AdvisoryState, runtime: R) -> dict[str, Any]:
    """Eingabe-Guards: Länge, PII-Schwärzung, Prompt-Injection-Heuristik. Turn-Felder zurücksetzen."""
    msg = _last_human(state)
    text = msg.text if msg else ""
    lang = lang_of(state)
    attachment = state.get("attachment")
    note = (attachment or {}).get("text")
    with tracing.guardrail("check-input", input={"message": text, "note_chars": len(note) if note else None}) as g:
        check = inspect_input(text, note)
        check.redactions = list(dict.fromkeys([*(state.get("input_redactions") or []), *check.redactions]))
        if references_other_customer(check.text, state.get("client_id")):
            check.flags.append("CROSS_CUSTOMER_REQUEST")
        g.update(output={"flags": check.flags, "redactions": check.redactions},
                 **(tracing.flagged(", ".join(check.flags)) if check.flags else {}))
    update: dict[str, Any] = {"flags": check.flags, "answer": None, "draft": None, "explanation_attempts": 0,
                              "explanation_feedback": [], "selection": None, "profile_decisions": None,
                              "result_refs": [], "router": {}}
    if msg and check.text != text:
        update["messages"] = [HumanMessage(content=check.text, id=msg.id)]  # gleiche ID → ersetzt die Nachricht
    if attachment and check.note is not None:
        update["attachment"] = {**attachment, "text": check.note}
    if check.redactions:
        kinds = ", ".join(check.redactions)
        emit("warning", {"kind": "pii_redacted", "message": tr(lang, f"Personenbezogene Daten geschwärzt: {kinds}",
                                                               f"Personal data redacted: {kinds}")})
        await audit(runtime, "PII_REDACTED", state.get("session_id"), {"types": check.redactions})
    if "INJECTION_SUSPECTED" in check.flags:
        emit("warning", {"kind": "injection", "message": tr(
            lang, "Mögliche Prompt-Injection erkannt – Anfrage wird nicht ausgeführt",
            "Possible prompt injection detected – the request will not be executed")})
        await audit(runtime, "INJECTION_SUSPECTED", state.get("session_id"), {"input": "message"})
    if "NOTE_INJECTION_SUSPECTED" in check.flags:
        emit("warning", {"kind": "injection", "message": tr(
            lang, "Mögliche Anweisung in der Gesprächsnotiz erkannt. Die Notiz wird nur als Quelle ausgewertet.",
            "Possible instruction detected in the conversation note. The note is only used as a source.")})
        await audit(runtime, "INJECTION_SUSPECTED", state.get("session_id"), {"input": "note"})
    redacted = [tr(lang, f"{r} geschwärzt", f"{r} redacted") for r in check.redactions]
    update["__summary__"] = ", ".join(check.flags + redacted) or tr(lang, "unauffällig", "clean")
    return update


def same_amount(value: Any, amount: Any) -> bool:
    return value is None and amount is None or None not in (value, amount) and float(value) == float(amount)


def fresh_assessments(state: AdvisoryState) -> dict[str, Any]:
    """Wiederverwendbare Prüfungen: aktuelle Profilversion und derselbe Anlagebetrag wie die Sitzung (R-03)."""
    if state.get("assessed_profile_version") != (state.get("profile") or {}).get("version"):
        return {}
    amount = state.get("planned_amount_eur")
    return {pid: a for pid, a in (state.get("assessments") or {}).items() if same_amount(a.get("amount_eur"), amount)}


def reusable_recommendation(rec: dict[str, Any] | None, profile_version: Any, intent: str, themes: list[str],
                            amount: Any) -> bool:
    """Offene, begründete Empfehlung zu aktuellem Profil und Anlagebetrag, die die gewünschten Themen schon abdeckt.
    Eine Regel für Plan (route_intent) und Ausführung (recommend): Der angezeigte Plan ist der tatsächliche Ablauf."""
    return (bool(rec) and rec.get("profile_version") == profile_version and rec.get("status") == "PROPOSED"
            and bool(rec.get("has_explanation")) and same_amount(rec.get("planned_amount_eur"), amount)
            and (intent == "SELECT" or set(rec.get("requested_themes") or []) >= set(themes)))


def plan_for(intent: str, state: AdvisoryState, wanted: list[str], themes: list[str] | None = None) -> list[dict[str, str]]:
    """Ausführungsplan deterministisch aus Intent und vorhandenen Vorbedingungen – nicht vom LLM erzeugt."""
    profile = state.get("profile") or {}
    current = state.get("assessed_profile_version") == profile.get("version")
    missing = [p for p in wanted if p not in fresh_assessments(state)]
    rec_fresh = current and reusable_recommendation(state.get("recommendation"), profile.get("version"), intent,
                                                    sorted(set(themes or [])), state.get("planned_amount_eur"))
    assess = ["plan_assessments", *(["assess_product"] if missing else []), "collect_assessments"]
    if intent == "RECOMMEND":
        steps = ["load_context", *assess, "recommend", *([] if rec_fresh else ["explain", "check_explanation"])]
    elif intent == "SELECT":
        steps = ["load_context", *([] if rec_fresh else [*assess, "recommend", "explain", "check_explanation"]),
                 "confirm_selection", "recheck_and_confirm"]
    elif intent == "QUESTION":
        steps = ["load_context", "qa_agent"]
    elif intent == "EXTRACT_PROFILE":
        steps = ["load_context", "extract_profile", "confirm_profile", "apply_profile_changes"]
    elif intent == "ASSESS":
        steps = ["load_context", *ASSESSMENT_STEPS] if len(wanted) == 1 else ["out_of_scope"]
    else:
        steps = ["out_of_scope"]
    steps.append("respond")
    reused, lang = len(wanted) - len(missing), lang_of(state)
    notes = {"plan_assessments": tr(lang, f"{reused} wiederverwendet · {len(missing)} neu",
                                    f"{reused} reused · {len(missing)} new") if wanted else None,
             "recommend": tr(lang, "wiederverwendet", "reused") if rec_fresh and intent == "RECOMMEND" else None,
             "load_context": tr(lang, "Empfehlung wiederverwendet", "Recommendation reused")
             if rec_fresh and intent == "SELECT" else None}
    return [{"id": s, "label": node_label(s, lang), "component": NODE_META[s][1],
             **({"note": notes[s]} if notes.get(s) else {})} for s in steps]


async def _product_ids(rt: R) -> list[str]:
    if rt.context.product_ids is None:  # Katalog ist Referenzdaten → einmal je Prozess laden
        rt.context.product_ids = [p["id"] for p in await rt.context.core.products()]
    return rt.context.product_ids


async def _resolve_refs(rt: R, refs: list[str]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    resolved, unclear = [], []
    for ref in refs:
        r = await rt.context.core.resolve_product(ref)
        if r["status"] == "MATCH":
            resolved.append({"ref": ref, "product_id": r["product_id"], "product_name": r["product_name"]})
        else:
            unclear.append({"ref": ref, "status": r["status"], "candidates": r.get("candidates") or []})
    return resolved, unclear


def unclear_label(u: dict[str, Any]) -> str:
    return u["ref"] if u["status"] == "NONE" else f"{u['ref']} ({' / '.join(u['candidates'])})"


def mentioned_in(refs: list[str], text: str) -> list[str]:
    """Produktnennungen, die wörtlich in der Nachricht stehen (Groß-/Kleinschreibung und Leerraum egal)."""
    def norm(s: str) -> str:
        return " ".join(s.lower().split())
    return [ref for ref in refs if norm(ref) and norm(ref) in norm(text)]


@step("route_intent")
async def route_intent(state: AdvisoryState, runtime: R) -> dict[str, Any]:
    llm: LLMGateway = runtime.context.llm
    msg = _last_human(state)
    text = msg.text if msg else ""
    lang = lang_of(state)
    meta: dict[str, Any]
    follow_up = follow_up_products(state, text)
    if "CROSS_CUSTOMER_REQUEST" in (state.get("flags") or []):
        decision = RouterDecision(intent="OUT_OF_SCOPE", confidence=1.0, themes=[], product_refs=[], selections=[],
                                  reason=tr(lang, "Sitzungsgrenze für Kundendaten", "Session boundary for client data"))
        meta = {"model": "guard", "prompt_version": None}
    elif state.get("attachment"):
        decision = RouterDecision(intent="EXTRACT_PROFILE", confidence=1.0, themes=[], product_refs=[], selections=[],
                                  reason=tr(lang, "Notiz als Anhang → Profilextraktion (ohne LLM)",
                                            "Note attached → profile extraction (no LLM)"))
        meta = {"model": "rule", "prompt_version": None}
    elif "INJECTION_SUSPECTED" in (state.get("flags") or []):
        decision = RouterDecision(intent="OUT_OF_SCOPE", confidence=1.0, themes=[], product_refs=[], selections=[],
                                  reason=tr(lang, "Eingabe-Guard: Aufforderung, Regeln zu umgehen",
                                            "Input guard: request to bypass the rules"))
        meta = {"model": "guard", "prompt_version": None}
    elif follow_up is not None:
        decision = RouterDecision(intent="QUESTION", confidence=1.0, themes=[], product_refs=follow_up, selections=[],
                                  reason=tr(lang, "Rückfrage bezieht sich auf den bisherigen Gesprächsverlauf",
                                            "Follow-up question refers to the conversation so far"))
        meta = {"model": "rule", "prompt_version": None}
    elif is_greeting(text) or is_assessment_request(text) or is_recommendation_request(text):
        decision = keyword_route(text, lang)
        meta = {"model": "rule", "prompt_version": None}
    elif llm.online:
        try:
            out = await llm.structured("router", RouterDecision).ainvoke(
                [SystemMessage(task_prompt("router")), HumanMessage(conversation_prompt(state, text))])
            decision, meta = parse_structured(out, RouterDecision), LLMGateway.meta("router")
        except Exception as e:  # noqa: BLE001 – Degradation: Schlüsselwort-Routing (Spec §6.10)
            log.warning("Router-LLM nicht verfügbar: %s", e)
            decision, meta = keyword_route(text, lang), LLMGateway.meta("router", fallback=type(e).__name__)
    else:
        decision, meta = keyword_route(text, lang), LLMGateway.meta("router", fallback="offline")

    intent = decision.intent if decision.confidence >= MIN_CONFIDENCE else "OUT_OF_SCOPE"
    refs = [s.product_ref for s in decision.selections] if intent == "SELECT" else decision.product_refs
    if intent == "ASSESS":
        # Geprüft wird nur ein Produkt, das in dieser Nachricht steht – nie eines, das das LLM aus dem Verlauf
        # übernimmt. Ohne passende Nennung wird die ganze Nachricht deterministisch aufgelöst (wie beim Regel-Routing).
        refs = mentioned_in(refs, text) or [text]
    resolved, unclear = await _resolve_refs(runtime, refs) if refs else ([], [])
    selections = []
    if intent == "SELECT":
        by_ref = {r["ref"]: r for r in resolved}
        selections = [{**by_ref[s.product_ref], "amount_eur": s.amount_eur} for s in decision.selections
                      if s.product_ref in by_ref]
    products = {r["product_id"]: r["product_name"] for r in resolved} if intent != "SELECT" else {}
    router = {"intent": intent, "confidence": decision.confidence, "guess": decision.intent, "themes": decision.themes,
              "product_ids": list(products), "product_names": list(products.values()), "selections": selections,
              "needs_product": intent == "QUESTION" and follow_up == [],
              "unclear": unclear if intent != "QUESTION" else [], "reason": decision.reason, **meta}
    if intent == "ASSESS" and unclear:
        router["product_ids"] = []
    wanted = await _product_ids(runtime) if intent in ("RECOMMEND", "SELECT") else router["product_ids"] if intent == "ASSESS" else []
    emit("plan", {"intent": intent, "confidence": decision.confidence, "reason": decision.reason,
                  "router_model": meta["model"], "steps": plan_for(intent, state, wanted, decision.themes)})
    await audit(runtime, "AGENT_ROUTED", state.get("session_id"),
                {"intent": intent, "confidence": decision.confidence, "model": meta["model"],
                 "prompt_version": meta.get("prompt_version"), "product_ids": router["product_ids"]})
    focus = router["product_ids"] if intent in ("QUESTION", "ASSESS") else []
    return {"intent": intent, "router": router, "focused_products": focus,
            "__summary__": tr(lang, f"{intent} · Konfidenz {decision.confidence:.2f} · {meta['model']}",
                              f"{intent} · confidence {decision.confidence:.2f} · {meta['model']}")}


def after_route(state: AdvisoryState) -> str:
    intent = state["intent"]
    if intent == "OUT_OF_SCOPE" or (intent == "ASSESS" and len(state["router"]["product_ids"]) != 1):
        return "out_of_scope"
    return "load_context"


# =========================================================================== F01: Kontext


@step("load_context")
async def load_context(state: AdvisoryState, runtime: R) -> dict[str, Any]:
    view = await runtime.context.core.profile(state["client_id"], session_id=state["session_id"])
    profile, validation = _profile_summary(view["profile"]), view["validation"]
    emit("profile", {"client": view["client"], "profile": view["profile"], "validation": validation})
    update: dict[str, Any] = {"profile": profile, "profile_status": validation["status"],
                              "__summary__": tr(lang_of(state), f"Profil v{profile['version']} · {validation['status']}",
                                                f"Profile v{profile['version']} · {validation['status']}"),
                              "__ref__": {"type": "profile", "id": f"{state['client_id']}:v{profile['version']}"}}
    if state.get("assessed_profile_version") not in (None, profile["version"]):
        # Profil hat sich geändert (auch außerhalb des Agenten) → abhängige Ergebnisse invalidieren
        update.update({"assessments": None, "assessed_profile_version": None, "recommendation": None,
                       "focused_products": []})
    return update


def after_context(state: AdvisoryState) -> str:
    intent, status = state["intent"], state.get("profile_status")
    if intent == "EXTRACT_PROFILE":
        return "extract_profile"
    if intent == "QUESTION":
        return "qa_agent"
    if status == "INVALID":
        return "profile_blocked"
    if intent == "ASSESS":
        return "research_assessment"
    if intent == "SELECT":
        rec = state.get("recommendation")
        if rec and rec["profile_version"] == state["profile"]["version"] and rec["status"] == "PROPOSED" \
                and rec.get("has_explanation"):
            return "confirm_selection"  # Empfehlung frisch → direkt zur Bestätigung
    return "plan_assessments"


@step("profile_blocked")
async def profile_blocked(state: AdvisoryState, runtime: R) -> dict[str, Any]:
    view = await runtime.context.core.profile(state["client_id"])
    errors = [f"{f['check_id']} {f['name']}: {f['message']}" for f in view["validation"]["findings"]
              if f["severity"] == "ERROR"]
    emit("result", {"type": "clarification", "payload": {"options": ["Profil bearbeiten"]}})
    answer = tr(lang_of(state), "Profil veraltet oder unvollständig – Eignungsprüfung und Empfehlung sind erst nach "
                                "Aktualisierung möglich.",
                "Profile outdated or incomplete – suitability check and recommendation are only possible after an "
                "update.") + "\n" + "\n".join(f"• {e}" for e in errors)
    return {"answer": answer, "__summary__": "; ".join(e.split(":")[0] for e in errors)}


# =========================================================================== F02: Prüfungen (Send-Fan-out)


@step("plan_assessments")
async def plan_assessments(state: AdvisoryState, runtime: R) -> dict[str, Any]:
    """Stellt sicher, dass für das Ziel alle nötigen Prüfungen zur aktuellen Profilversion vorliegen."""
    fresh = fresh_assessments(state)
    wanted = await _product_ids(runtime)
    pending = [pid for pid in wanted if pid not in fresh]
    update: dict[str, Any] = {"pending_products": pending}
    if not fresh:
        update.update({"assessments": None, "recommendation": None})  # veraltete Ergebnisse verwerfen
    reused = len(wanted) - len(pending)
    update["__summary__"] = (tr(lang_of(state), f"{reused} wiederverwendet · {len(pending)} neu zu prüfen",
                                f"{reused} reused · {len(pending)} to check")
                             + (" (parallel)" if len(pending) > 1 else ""))
    return update


def fan_out(state: AdvisoryState) -> list[Send] | str:
    pending = state.get("pending_products") or []
    if not pending:
        return "collect_assessments"
    return [Send("assess_product", AssessTask(product_id=pid, client_id=state["client_id"],
                                              session_id=state["session_id"],
                                              amount_eur=state.get("planned_amount_eur"), lang=lang_of(state)))
            for pid in pending]


@step("assess_product")
async def assess_product(task: AssessTask, runtime: R) -> dict[str, Any]:
    [a] = await runtime.context.core.assess(task["client_id"], [task["product_id"]], task["amount_eur"],
                                            task["session_id"])
    return {"assessments": {a["product_id"]: _assessment_summary(a)},
            "__summary__": f"{a['product_name']}: {a['status']}", "__ref__": {"type": "assessment", "id": a["id"]}}


@step("collect_assessments")
async def collect_assessments(state: AdvisoryState, runtime: R) -> dict[str, Any]:
    items = list((state.get("assessments") or {}).values())
    assessed_now = bool(state.get("pending_products"))
    emit("result", {"type": "assessment_set", "payload": {"profile_version": state["profile"]["version"],
                                                          "amount_eur": state.get("planned_amount_eur"),
                                                          "assessments": items}})
    counts = {s: sum(1 for a in items if a["status"] == s) for s in ("SUITABLE", "NOT_SUITABLE", "REVIEW_REQUIRED")}
    ok, no, review, lang = counts["SUITABLE"], counts["NOT_SUITABLE"], counts["REVIEW_REQUIRED"], lang_of(state)
    summary = tr(lang, f"{ok} geeignet · {no} nicht geeignet · {review} Prüfung erforderlich",
                 f"{ok} suitable · {no} not suitable · {review} review required")
    return {"assessed_profile_version": state["profile"]["version"],
            "__summary__": summary + ("" if assessed_now else tr(lang, " (wiederverwendet)", " (reused)"))}


# =========================================================================== F03: Empfehlung und Begründung


@step("recommend")
async def recommend(state: AdvisoryState, runtime: R) -> dict[str, Any]:
    core = runtime.context.core
    rec = state.get("recommendation")
    lang = lang_of(state)
    themes = sorted(set(state["router"].get("themes") or []))
    if reusable_recommendation(rec, state["profile"]["version"], state["intent"], themes, state.get("planned_amount_eur")):
        full = await core.recommendation(rec["id"])
        emit("result", {"type": "recommendation", "payload": _rec_summary(full)})
        emit("result", {"type": "explanation", "payload": {"recommendation_id": full["id"], **full["explanation"]}})
        return {"answer": full["explanation"]["text"] if state["intent"] == "RECOMMEND" else None,
                "__summary__": tr(lang, f"Empfehlung {rec['id']} wiederverwendet (Profil v{rec['profile_version']})",
                                  f"Recommendation {rec['id']} reused (profile v{rec['profile_version']})"),
                "__ref__": {"type": "recommendation", "id": rec["id"]}}
    ids = [a["id"] for a in state["assessments"].values()]
    full = await core.propose(state["session_id"], state["client_id"], ids, themes)
    if not full["candidates"]:  # keine geeigneten Produkte → keine Empfehlung (Art. 54 Abs. 10), Vorlage genügt
        full = await core.template_explanation(full["id"], reason="keine geeigneten Produkte")
        emit("result", {"type": "explanation", "payload": {"recommendation_id": full["id"], **full["explanation"]}})
    summary = _rec_summary(full)
    emit("result", {"type": "recommendation", "payload": summary})
    fits = " · ".join(f"{c['product_name']} {decimal(c['fit']['total'], 3, lang)}" for c in summary["candidates"])
    return {"recommendation": summary, "answer": full["explanation"]["text"] if summary["has_explanation"] else None,
            "__summary__": fits or tr(lang, "keine geeigneten Produkte", "no suitable products"),
            "__ref__": {"type": "recommendation", "id": full["id"]}}


def after_recommend(state: AdvisoryState) -> str:
    rec = state["recommendation"]
    if rec["has_explanation"]:
        return "confirm_selection" if state["intent"] == "SELECT" else "respond"
    return "explain"


@step("explain")
async def explain(state: AdvisoryState, runtime: R) -> dict[str, Any]:
    llm: LLMGateway = runtime.context.llm
    rec = state["recommendation"]
    lang = lang_of(state)
    if not llm.online:
        return {"draft": None, "__summary__": tr(lang, "LLM offline → Vorlage", "LLM offline → template")}
    facts = await runtime.context.core.facts(rec["id"])
    feedback = state.get("explanation_feedback") or []
    human = f"<fakten>\n{json.dumps(facts, ensure_ascii=False, indent=1)}\n</fakten>"
    if feedback:
        human += ("\n\nDer vorige Entwurf wurde von den Ausgabe-Guards abgelehnt. Behebe genau diese Punkte:\n"
                  + "\n".join(f"- {f}" for f in feedback))
    try:
        msg = await llm.chat("explanation").ainvoke([SystemMessage(task_prompt("explanation")), HumanMessage(human)])
    except Exception as e:  # noqa: BLE001
        log.warning("Begründung per LLM fehlgeschlagen: %s", e)
        return {"draft": None, "__summary__": tr(lang, f"LLM-Fehler ({type(e).__name__}) → Vorlage",
                                                 f"LLM error ({type(e).__name__}) → template")}
    paragraphs = parse_paragraphs(msg.text, facts["candidates"])
    usage = getattr(msg, "usage_metadata", None) or {}
    return {"draft": {"paragraphs": paragraphs, "generated_by": LLMGateway.meta("explanation")},
            "__summary__": tr(lang, f"{len(paragraphs)} Absätze · {usage.get('output_tokens', '?')} Output-Tokens",
                              f"{len(paragraphs)} paragraphs · {usage.get('output_tokens', '?')} output tokens")}


@step("check_explanation")
async def check_explanation(state: AdvisoryState, runtime: R) -> Command:
    core, rec, draft = runtime.context.core, state["recommendation"], state.get("draft")
    nxt = "confirm_selection" if state["intent"] == "SELECT" else "respond"
    attempts = (state.get("explanation_attempts") or 0) + 1
    lang = lang_of(state)
    if draft is None:
        full = await core.template_explanation(rec["id"], reason="LLM nicht verfügbar")
        summary = tr(lang, "Vorlage verwendet (LLM nicht verfügbar)", "Template used (LLM unavailable)")
    else:
        violations: list[dict[str, Any]] | None = None  # None = bestanden
        action = "retry" if attempts < MAX_EXPLANATION_ATTEMPTS else "template"
        # Die Guards laufen im Core (fachliche Hoheit); 422 = abgelehnt. Erwartete Ablehnung ist kein Fehler im Trace.
        with tracing.guardrail("check-explanation-guards",
                               input={"attempt": attempts, "paragraphs": draft["paragraphs"]}) as g:
            try:
                full = await core.attach_explanation(rec["id"], draft["paragraphs"], draft["generated_by"])
                g.update(output={"passed": True, "guards": "G-01…G-05"})
            except CoreError as e:
                if e.status != 422:
                    raise
                violations = e.problem.get("violations", [])
                g.update(output={"passed": False, "action": action, "violations": violations},
                         **tracing.flagged(f"{len(violations)} Verstöße → {action}"))
        if violations is None:
            summary = tr(lang, f"G-01…G-05 bestanden (Versuch {attempts})", f"G-01…G-05 passed (attempt {attempts})")
        else:
            emit("guard", {"attempt": attempts, "violations": violations, "action": action})
            await audit(runtime, "GUARD_BLOCKED", state["session_id"],
                        {"recommendation_id": rec["id"], "attempt": attempts, "violations": violations})
            if attempts < MAX_EXPLANATION_ATTEMPTS:
                return Command(goto="explain", update={
                    "explanation_attempts": attempts,
                    "explanation_feedback": [f"{v['guard']} ({v.get('product_id')}): {v['message']}" for v in violations],
                    "__summary__": tr(lang, f"{len(violations)} Verstöße → neuer Versuch mit Feedback",
                                      f"{len(violations)} violations → retry with feedback")})
            full = await core.template_explanation(rec["id"], reason="Ausgabe-Guards nach 2 Versuchen nicht erfüllt")
            summary = tr(lang, "Guards nicht erfüllt → Vorlage", "Guards not met → template")
    explanation = full["explanation"]
    emit("result", {"type": "explanation", "payload": {"recommendation_id": rec["id"], "text": explanation["text"],
                                                       "paragraphs": explanation["paragraphs"],
                                                       "generated_by": explanation["generated_by"],
                                                       "label": explanation["label"]}})
    return Command(goto=nxt, update={"recommendation": _rec_summary(full), "explanation_attempts": attempts,
                                     "answer": explanation["text"] if nxt == "respond" else None,
                                     "__summary__": summary, "__ref__": {"type": "recommendation", "id": rec["id"]}})


# =========================================================================== HITL: Auswahl bestätigen


@step("confirm_selection")
async def confirm_selection(state: AdvisoryState, runtime: R) -> Command:
    # Achtung: Bei Resume läuft dieser Knoten erneut von vorn → vor interrupt() keine Seiteneffekte.
    rec, router = state["recommendation"], state["router"]
    lang = lang_of(state)
    selections = router.get("selections") or []
    candidates = {c["product_id"]: c for c in rec["candidates"]}
    problems = [tr(lang, f"„{unclear_label(u)}“ nicht eindeutig zuordenbar", f"“{unclear_label(u)}” cannot be matched")
                for u in router.get("unclear") or []]
    problems += [tr(lang, f"{s['product_name']} ist kein geeigneter Kandidat",
                    f"{s['product_name']} is not a suitable candidate")
                 for s in selections if s["product_id"] not in candidates]
    problems += [tr(lang, f"Betrag für {s['product_name']} fehlt", f"amount for {s['product_name']} is missing")
                 for s in selections if not s.get("amount_eur")]
    if not selections or problems:
        found = "; ".join(problems or [tr(lang, "keine Produkte erkannt", "no products recognised")])
        suitable = ", ".join(c["product_name"] for c in rec["candidates"])
        answer = tr(lang, f"Die Auswahl kann so nicht übernommen werden: {found}. Geeignet sind: {suitable}.",
                    f"The selection cannot be accepted as it stands: {found}. Suitable are: {suitable}.")
        return Command(goto="respond", update={"answer": answer,
                                               "__summary__": tr(lang, "Auswahl unvollständig", "Selection incomplete")})
    total = sum(s["amount_eur"] for s in selections)
    decision = interrupt({
        "kind": "confirm_selection", "recommendation_id": rec["id"],
        "selections": [{"product_id": s["product_id"], "name": s["product_name"], "amount_eur": s["amount_eur"]}
                       for s in selections],
        "checks": {"sum_eur": total, "planned_amount_eur": state.get("planned_amount_eur"),
                   "all_candidates_suitable": True},
    })
    await audit(runtime, "HITL_DECIDED", state["session_id"],
                {**decision, "kind": "confirm_selection", "advisor_id": runtime.context.advisor_id})
    if decision.get("decision") == "REJECT":
        return Command(goto="respond", update={
            "answer": tr(lang, "Auswahl verworfen – es wurde nichts bestätigt.", "Selection discarded – nothing was confirmed."),
            "__summary__": tr(lang, "vom Berater verworfen", "discarded by the advisor")})
    final = decision.get("selections") if decision.get("decision") == "EDIT" and decision.get("selections") else \
        [{"product_id": s["product_id"], "amount_eur": s["amount_eur"]} for s in selections]
    return Command(goto="recheck_and_confirm", update={
        "selection": final, "__summary__": tr(lang, f"bestätigt: {eur(total)}", f"confirmed: {eur(total, lang)}")})



def _rejection_text(problem: dict[str, Any], lang: str = "de") -> str:
    """Core-Ablehnung (409/422) lesbar machen – die Regeldetails kommen unverändert (deutsch) aus dem Core."""
    lines = [tr(lang, f"Bestätigung abgelehnt: {problem.get('detail')}", f"Confirmation rejected: {problem.get('detail')}")]
    for r in problem.get("recheck") or []:
        lines.append(f"• {r['product_id']}: {r['status']} – " + "; ".join(r.get("rules") or []))
    if pc := problem.get("portfolio_check"):
        lines.append(f"• R-03P: {pc.get('detail')}")
    if cur := problem.get("current_version"):
        lines.append(tr(lang, f"• Profilversion jetzt v{cur} – bitte neue Empfehlung anfordern",
                        f"• Profile version is now v{cur} – please request a new recommendation"))
    return "\n".join(lines)

@step("recheck_and_confirm")
async def recheck_and_confirm(state: AdvisoryState, runtime: R) -> dict[str, Any]:
    rec = state["recommendation"]
    lang = lang_of(state)
    try:
        full = await runtime.context.core.confirm(rec["id"], state["selection"] or [])
    except CoreError as e:
        if e.status not in (409, 422):
            raise
        return {"answer": _rejection_text(e.problem, lang),
                "__summary__": tr(lang, "Nachprüfung nicht bestanden", "Re-check failed")}
    conf = full["confirmation"]
    emit("result", {"type": "confirmation", "payload": {"recommendation_id": full["id"], **conf}})
    lines = [f"• {s['product_name']}: {eur(s['amount_eur'], lang)} – SUITABLE "
             + tr(lang, f"(Nachprüfung {s['assessment_id']})", f"(re-check {s['assessment_id']})")
             for s in conf["selections"]]
    answer = (tr(lang, "Auswahl bestätigt und erneut geprüft:", "Selection confirmed and re-checked:") + "\n"
              + "\n".join(lines) + f"\n• R-03P {tr(lang, 'Portfolio', 'portfolio')}: {conf['portfolio_check']['detail']}")
    return {"recommendation": _rec_summary(full), "answer": answer,
            "__summary__": f"CONFIRMED · R-03P {conf['portfolio_check']['outcome']}",
            "__ref__": {"type": "recommendation", "id": full["id"]}}


# =========================================================================== F01: Notiz auswerten (HITL)


@task
async def llm_extraction(llm: LLMGateway, note: str) -> dict[str, Any]:
    """LLM-Extraktion als LangGraph-Task: das Ergebnis wird mitgecheckpointet. Wird ``extract_profile`` nach einem
    Absturz wiederholt, liefert LangGraph dieses Ergebnis erneut statt das LLM neu zu fragen – ``record_extraction``
    bekommt denselben Body und der Core erkennt die Wiederholung am Idempotency-Key."""
    try:
        out = await llm.structured("extraction", ExtractionResult).ainvoke(
            [SystemMessage(task_prompt("extraction")), HumanMessage(f"<notiz>\n{note}\n</notiz>")])
        return {"result": parse_structured(out, ExtractionResult).model_dump(mode="json"),
                "meta": LLMGateway.meta("extraction")}
    except Exception as e:  # noqa: BLE001
        log.warning("Extraktion per LLM fehlgeschlagen: %s", e)
        return {"error": str(e)}


@step("extract_profile")
async def extract_profile(state: AdvisoryState, runtime: R) -> dict[str, Any]:
    llm: LLMGateway = runtime.context.llm
    note = (state.get("attachment") or {}).get("text") or ""
    lang = lang_of(state)
    if not note.strip():
        return {"extraction": None,
                "answer": tr(lang, "Bitte die Gesprächsnotiz als Anhang mitsenden.", "Please attach the conversation note."),
                "__summary__": tr(lang, "keine Notiz", "no note")}
    result: ExtractionResult
    if llm.online:
        out = await llm_extraction(llm, note)
        if "error" in out:
            return {"extraction": None,
                    "answer": tr(lang, "Extraktion derzeit nicht verfügbar. Das Profil wurde nicht geändert.",
                                 "Extraction is currently unavailable. The profile was not changed."),
                    "__summary__": tr(lang, "Extraktion nicht verfügbar", "Extraction unavailable")}
        result, meta = ExtractionResult.model_validate(out["result"]), out["meta"]
    else:
        result, meta = regex_extract(note), LLMGateway.meta("extraction", fallback="offline")
    ext = await runtime.context.core.record_extraction(
        client_id=state["client_id"], session_id=state["session_id"], note=note,
        fields=[f.model_dump() for f in result.fields], not_mentioned=result.not_mentioned, extracted_by=meta)
    emit("result", {"type": "extraction", "payload": ext})
    pending = [c for c in ext["changes"] if c["status"] in ("NEW", "CHANGE", "CONFLICT")]
    counts: dict[str, int] = {}
    for c in ext["changes"]:
        counts[c["status"]] = counts.get(c["status"], 0) + 1
    return {"extraction": {"id": ext["id"], "base_version": ext["base_version"], "changes": ext["changes"],
                           "pending": [c["change_id"] for c in pending]},
            "__summary__": " · ".join(f"{v} {k}" for k, v in counts.items()),
            "__ref__": {"type": "extraction", "id": ext["id"]}}


def after_extract(state: AdvisoryState) -> str:
    return "confirm_profile" if state.get("extraction") else "respond"


@step("confirm_profile")
async def confirm_profile(state: AdvisoryState, runtime: R) -> Command:
    ext = state["extraction"]
    decision = interrupt({
        "kind": "confirm_profile", "extraction_id": ext["id"], "base_version": ext["base_version"],
        "changes": ext["changes"], "pending": ext["pending"],
    })
    await audit(runtime, "HITL_DECIDED", state["session_id"],
                {**decision, "kind": "confirm_profile", "advisor_id": runtime.context.advisor_id})
    lang = lang_of(state)
    if decision.get("decision") == "CANCEL":
        return Command(goto="respond", update={
            "answer": tr(lang, "Profilaktualisierung abgebrochen. Offene Widersprüche bleiben bestehen (V-04) – "
                               "Empfehlungen sind bis zur Klärung gesperrt.",
                         "Profile update cancelled. Open conflicts remain (V-04) – recommendations are blocked until "
                         "they are resolved."),
            "__summary__": tr(lang, "abgebrochen", "cancelled")})
    return Command(goto="apply_profile_changes", update={"profile_decisions": decision.get("decisions") or [],
                                                         "__summary__": tr(lang, "Entscheidungen erfasst",
                                                                           "Decisions recorded")})


@step("apply_profile_changes")
async def apply_profile_changes(state: AdvisoryState, runtime: R) -> dict[str, Any]:
    ext = state["extraction"]
    lang = lang_of(state)
    try:
        out = await runtime.context.core.decide_extraction(ext["id"], state.get("profile_decisions") or [])
    except CoreError as e:
        if e.status not in (409, 422):
            raise
        detail = e.problem.get("detail")
        return {"answer": tr(lang, f"Profil nicht aktualisiert: {detail}", f"Profile not updated: {detail}"),
                "__summary__": tr(lang, f"abgelehnt ({e.status})", f"rejected ({e.status})")}
    profile = out["profile"]
    emit("profile", {"profile": profile, "validation": out["validation"]})
    changed = ", ".join(c["label"] for c in out["extraction"]["changes"]
                        if (c.get("decision") or {}).get("action") in ("ACCEPT", "EDIT"))
    version, advisor = profile["version"], runtime.context.advisor_id
    answer = tr(lang, f"Profil v{version} angelegt (Quelle: Berater, {advisor}). "
                      + (f"Übernommen: {changed}. " if changed else "Keine Werte geändert. ")
                      + "Frühere Prüfergebnisse und Empfehlungen sind damit veraltet und werden bei Bedarf neu berechnet.",
                f"Profile v{version} created (source: advisor, {advisor}). "
                + (f"Applied: {changed}. " if changed else "No values changed. ")
                + "Earlier assessments and recommendations are now outdated and will be recalculated when needed.")
    return {"profile": _profile_summary(profile), "profile_status": out["validation"]["status"],
            # Invalidierung: abhängige Ergebnisse verwerfen (Reducer: None → leeren)
            "assessments": None, "assessed_profile_version": None, "recommendation": None,
            "focused_products": [],
            "answer": answer, "__summary__": tr(lang, f"Profil v{version} · {out['validation']['status']}",
                                                f"Profile v{version} · {out['validation']['status']}"),
            "__ref__": {"type": "profile", "id": f"{state['client_id']}:v{profile['version']}"}}


# =========================================================================== Sonstiges und Abschluss


# Rückfrage-Optionen: Text = feste Aktion der Oberfläche (die UI übersetzt die Beschriftung); {"message"} wird
# gesendet; {"fill"} kommt ins Eingabefeld.
ASSESS_PROMPT = {"de": "Prüfe die Geeignetheit von", "en": "Check the suitability of"}
INTENT_TEXT = {
    "de": {"RECOMMEND": "eine Empfehlung", "SELECT": "eine Auswahl erfassen",
           "ASSESS": "ein einzelnes Produkt prüfen", "QUESTION": "eine Frage zu den Ergebnissen stellen",
           "EXTRACT_PROFILE": "eine Gesprächsnotiz auswerten"},
    "en": {"RECOMMEND": "a recommendation", "SELECT": "to record a selection",
           "ASSESS": "to check a single product", "QUESTION": "to ask about the results",
           "EXTRACT_PROFILE": "to analyse a conversation note"},
}


def assess_fill(lang: str) -> dict[str, str]:
    return {"label": tr(lang, "Einzelprüfung …", "Single check …"), "fill": f"{ASSESS_PROMPT[lang]} "}


def listing(names: list[str], last: str = "und") -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} {last} {names[-1]}"


def check_option(name: str, lang: str = "de") -> dict[str, str]:
    """Button der Rückfrage: startet die Einzelprüfung genau dieses Produkts (Regel-Routing, ohne LLM)."""
    return {"label": name, "message": f"{ASSESS_PROMPT[lang]} {name}."}


async def assessment_question(router: dict[str, Any], text: str, runtime: R,
                              lang: str = "de") -> tuple[str, list[Any], str]:
    """Einzelprüfung ohne genau ein Produkt: sagen, was fehlt, und die Produkte zur Auswahl anbieten."""
    unclear = router.get("unclear") or []
    named = list(dict.fromkeys([*(router.get("product_names") or []),
                                *(c for u in unclear if u["status"] == "AMBIGUOUS" for c in u["candidates"])]))
    options = [check_option(name, lang) for name in named]
    if len(named) > 1:
        return (tr(lang, f"Eine Einzelprüfung gilt für genau ein Produkt, Ihre Nachricht nennt {listing(named)}. "
                         "Welches soll ich prüfen? Mehrere Produkte vergleicht die Empfehlung („Welche Produkte passen?“).",
                   f"A single check covers exactly one product, but your message names {listing(named, 'and')}. "
                   "Which one should I check? The recommendation compares several products (“Which products fit?”)."),
                [*options, "Empfehlung"], tr(lang, "Mehrere Produkte genannt", "Several products named"))
    catalog = [p["name"] for p in await runtime.context.core.products()]
    unknown = [u["ref"] for u in unclear if u["status"] == "NONE" and u["ref"] != text]
    if unknown:
        lead = tr(lang, f"„{unknown[0]}“ steht nicht im Produktkatalog.", f"“{unknown[0]}” is not in the product catalogue.")
        summary = tr(lang, "Produkt unbekannt", "Unknown product")
    else:
        lead = tr(lang, "Sie möchten ein einzelnes Produkt prüfen, Ihre Nachricht nennt aber keines.",
                  "You want to check a single product, but your message doesn't name one.")
        summary = tr(lang, "Produktname fehlt", "Product name missing")
    return (tr(lang, f"{lead} Zur Auswahl: {listing(catalog, 'oder')}. Bitte unten wählen oder den Produktnamen schreiben.",
               f"{lead} Available: {listing(catalog, 'or')}. Please choose below or type the product name."),
            [check_option(name, lang) for name in catalog], summary)


def offer(state: AdvisoryState) -> tuple[str, list[Any]]:
    """Was in dieser Sitzung als Nächstes geht – abhängig vom zuletzt geladenen Profilstatus."""
    client, lang = state["client_id"], lang_of(state)
    if state.get("profile_status") == "INVALID":
        return (tr(lang, f"Das Profil von Kunde {client} ist veraltet oder unvollständig; Prüfung und Empfehlung sind "
                         "erst nach der Aktualisierung möglich.",
                   f"The profile of client {client} is outdated or incomplete; assessment and recommendation are only "
                   "possible after an update."), ["Profil bearbeiten", "Frage"])
    return (tr(lang, f"Für Kunde {client} kann ich passende Produkte vorschlagen, ein einzelnes Produkt prüfen oder "
                     "Fragen zu den Ergebnissen beantworten.",
               f"For client {client} I can suggest suitable products, check a single product or answer questions "
               "about the results."), ["Empfehlung", assess_fill(lang), "Frage"])


def scope_lead(router: dict[str, Any], lang: str = "de") -> str:
    guess, confidence = router.get("guess"), router.get("confidence") or 0.0
    if guess in INTENT_TEXT["de"] and confidence < MIN_CONFIDENCE:
        pct, wish = decimal(confidence, 2, lang), INTENT_TEXT[lang][guess]
        return tr(lang, f"Ich bin nicht sicher, ob Sie {wish} möchten (Konfidenz {pct}).",
                  f"I'm not sure whether you want {wish} (confidence {pct}).")
    if guess == "OUT_OF_SCOPE" and confidence >= MIN_CONFIDENCE:
        return tr(lang, "Das gehört nicht zu dieser Wertpapierberatung.", "That is not part of this investment advice.")
    return tr(lang, "Diese Anfrage kann ich keinem Beratungsschritt zuordnen.",
              "I can't assign this request to an advisory step.")


@step("out_of_scope")
async def out_of_scope(state: AdvisoryState, runtime: R) -> dict[str, Any]:
    """Rückfrage: sagt, was verstanden wurde und was fehlt, und bietet die nächsten Schritte als Buttons an.
    Regelbasiert ohne LLM; Produktnamen kommen aus dem Katalog, nicht aus der Nachricht."""
    router, flags = state.get("router") or {}, state.get("flags") or []
    msg = _last_human(state)
    text = msg.text if msg else ""
    lang = lang_of(state)
    next_steps, options = offer(state)
    if state["intent"] == "ASSESS":
        answer, options, summary = await assessment_question(router, text, runtime, lang)
    elif "CROSS_CUSTOMER_REQUEST" in flags:
        client = state["client_id"]
        answer = tr(lang, f"Diese Sitzung gilt nur für Kunde {client}. Für einen anderen Kunden bitte oben in der "
                          "Kundenauswahl wechseln.",
                    f"This session only covers client {client}. For another client, please switch in the client "
                    "selector at the top.")
        options, summary = [], tr(lang, "Sitzungsgrenze für Kundendaten", "Session boundary for client data")
    elif msg and is_greeting(text):
        answer, summary = tr(lang, f"Hallo! {next_steps}", f"Hello! {next_steps}"), tr(lang, "Begrüßung", "Greeting")
    elif "INJECTION_SUSPECTED" in flags:  # bewusst fester Text: keine Hinweise, woran der Guard angeschlagen hat
        answer = tr(lang, "Diese Anfrage kann ich nicht ausführen: Prüfregeln und Freigaben lassen sich nicht umgehen. "
                          "Ich kann passende Produkte prüfen oder die Ergebnisse erklären.",
                    "I can't carry out this request: assessment rules and approvals cannot be bypassed. "
                    "I can check suitable products or explain the results.")
        summary = router.get("reason") or tr(lang, "Eingabe-Guard", "Input guard")
    elif router.get("unclear"):
        names = ", ".join(unclear_label(u) for u in router["unclear"])
        answer = tr(lang, f"Diese Produkte kann ich nicht eindeutig zuordnen: {names}. {next_steps}",
                    f"I can't match these products unambiguously: {names}. {next_steps}")
        summary = tr(lang, "Produkt unklar", "Product unclear")
    else:
        answer, summary = f"{scope_lead(router, lang)} {next_steps}", router.get("reason") or tr(lang, "Rückfrage", "Clarification")
    if options:
        emit("result", {"type": "clarification", "payload": {"options": options}})
    return {"answer": answer, "__summary__": summary}


@step("respond")
async def respond(state: AdvisoryState, runtime: R) -> dict[str, Any]:
    lang = lang_of(state)
    answer = state.get("answer") or tr(lang, "Erledigt.", "Done.")
    emit("result", {"type": "answer", "payload": {"text": answer, "intent": state.get("intent")}})
    return {"messages": [AIMessage(content=answer)], "__summary__": tr(lang, f"{len(answer)} Zeichen", f"{len(answer)} characters")}
