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
from advisory_agent.graph.events import NODE_META, audit, emit, step
from advisory_agent.graph.assessment import ASSESSMENT_STEPS
from advisory_agent.graph.state import AdvisoryState, AgentContext, AssessTask
from advisory_agent.guards import inspect_input, references_other_customer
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


def _fmt_eur(v: float | int | str | None) -> str:
    return "–" if v is None else f"{float(v):,.0f} €".replace(",", ".")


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
        emit("warning", {"kind": "pii_redacted", "message": f"Personenbezogene Daten geschwärzt: {', '.join(check.redactions)}"})
        await audit(runtime, "PII_REDACTED", state.get("session_id"), {"types": check.redactions})
    if "INJECTION_SUSPECTED" in check.flags:
        emit("warning", {"kind": "injection", "message": "Mögliche Prompt-Injection erkannt – Anfrage wird nicht ausgeführt"})
        await audit(runtime, "INJECTION_SUSPECTED", state.get("session_id"), {"input": "message"})
    if "NOTE_INJECTION_SUSPECTED" in check.flags:
        emit("warning", {"kind": "injection", "message": "Mögliche Anweisung in der Gesprächsnotiz erkannt. Die Notiz wird nur als Quelle ausgewertet."})
        await audit(runtime, "INJECTION_SUSPECTED", state.get("session_id"), {"input": "note"})
    update["__summary__"] = ", ".join(check.flags + [f"{r} geschwärzt" for r in check.redactions]) or "unauffällig"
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
    reused = len(wanted) - len(missing)
    notes = {"plan_assessments": f"{reused} wiederverwendet · {len(missing)} neu" if wanted else None,
             "recommend": "wiederverwendet" if rec_fresh and intent == "RECOMMEND" else None,
             "load_context": "Empfehlung wiederverwendet" if rec_fresh and intent == "SELECT" else None}
    return [{"id": s, "label": NODE_META[s][0], "component": NODE_META[s][1],
             **({"note": notes[s]} if notes.get(s) else {})} for s in steps]


async def _product_ids(rt: R) -> list[str]:
    if rt.context.product_ids is None:  # Katalog ist Referenzdaten → einmal je Prozess laden
        rt.context.product_ids = [p["id"] for p in await rt.context.core.products()]
    return rt.context.product_ids


async def _resolve_refs(rt: R, refs: list[str]) -> tuple[list[dict[str, Any]], list[str]]:
    resolved, unclear = [], []
    for ref in refs:
        r = await rt.context.core.resolve_product(ref)
        if r["status"] == "MATCH":
            resolved.append({"ref": ref, "product_id": r["product_id"], "product_name": r["product_name"]})
        else:
            unclear.append(ref if r["status"] == "NONE" else f"{ref} ({' / '.join(r['candidates'])})")
    return resolved, unclear


@step("route_intent")
async def route_intent(state: AdvisoryState, runtime: R) -> dict[str, Any]:
    llm: LLMGateway = runtime.context.llm
    msg = _last_human(state)
    text = msg.text if msg else ""
    meta: dict[str, Any]
    follow_up = follow_up_products(state, text)
    if "CROSS_CUSTOMER_REQUEST" in (state.get("flags") or []):
        decision = RouterDecision(intent="OUT_OF_SCOPE", confidence=1.0, themes=[], product_refs=[], selections=[],
                                  reason="Sitzungsgrenze für Kundendaten")
        meta = {"model": "guard", "prompt_version": None}
    elif state.get("attachment"):
        decision = RouterDecision(intent="EXTRACT_PROFILE", confidence=1.0, themes=[], product_refs=[], selections=[],
                                  reason="Notiz als Anhang → Profilextraktion (ohne LLM)")
        meta = {"model": "rule", "prompt_version": None}
    elif "INJECTION_SUSPECTED" in (state.get("flags") or []):
        decision = RouterDecision(intent="OUT_OF_SCOPE", confidence=1.0, themes=[], product_refs=[], selections=[],
                                  reason="Eingabe-Guard: Aufforderung, Regeln zu umgehen")
        meta = {"model": "guard", "prompt_version": None}
    elif follow_up is not None:
        decision = RouterDecision(intent="QUESTION", confidence=1.0, themes=[], product_refs=follow_up, selections=[],
                                  reason="Rückfrage bezieht sich auf den bisherigen Gesprächsverlauf")
        meta = {"model": "rule", "prompt_version": None}
    elif is_greeting(text) or is_assessment_request(text) or is_recommendation_request(text):
        decision = keyword_route(text)
        meta = {"model": "rule", "prompt_version": None}
    elif llm.online:
        try:
            out = await llm.structured("router", RouterDecision).ainvoke(
                [SystemMessage(task_prompt("router")), HumanMessage(conversation_prompt(state, text))])
            decision, meta = parse_structured(out, RouterDecision), LLMGateway.meta("router")
        except Exception as e:  # noqa: BLE001 – Degradation: Schlüsselwort-Routing (Spec §6.10)
            log.warning("Router-LLM nicht verfügbar: %s", e)
            decision, meta = keyword_route(text), LLMGateway.meta("router", fallback=type(e).__name__)
    else:
        decision, meta = keyword_route(text), LLMGateway.meta("router", fallback="offline")

    intent = decision.intent if decision.confidence >= MIN_CONFIDENCE else "OUT_OF_SCOPE"
    refs = [s.product_ref for s in decision.selections] if intent == "SELECT" else decision.product_refs
    resolved, unclear = await _resolve_refs(runtime, refs) if refs else ([], [])
    selections = []
    if intent == "SELECT":
        by_ref = {r["ref"]: r for r in resolved}
        selections = [{**by_ref[s.product_ref], "amount_eur": s.amount_eur} for s in decision.selections
                      if s.product_ref in by_ref]
    router = {"intent": intent, "confidence": decision.confidence, "themes": decision.themes,
              "product_ids": [r["product_id"] for r in resolved if intent != "SELECT"], "selections": selections,
              "needs_product": intent == "QUESTION" and follow_up == [],
              "unclear_refs": unclear if intent != "QUESTION" else [], "reason": decision.reason, **meta}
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
            "__summary__": f"{intent} · Konfidenz {decision.confidence:.2f} · {meta['model']}"}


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
                              "__summary__": f"Profil v{profile['version']} · {validation['status']}",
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
    answer = ("Profil veraltet oder unvollständig – Eignungsprüfung und Empfehlung sind erst nach Aktualisierung "
              "möglich.\n" + "\n".join(f"• {e}" for e in errors))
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
    update["__summary__"] = (f"{len(wanted) - len(pending)} wiederverwendet · {len(pending)} neu zu prüfen"
                             + (" (parallel)" if len(pending) > 1 else ""))
    return update


def fan_out(state: AdvisoryState) -> list[Send] | str:
    pending = state.get("pending_products") or []
    if not pending:
        return "collect_assessments"
    return [Send("assess_product", AssessTask(product_id=pid, client_id=state["client_id"],
                                              session_id=state["session_id"],
                                              amount_eur=state.get("planned_amount_eur"))) for pid in pending]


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
    summary = (f"{counts['SUITABLE']} geeignet · {counts['NOT_SUITABLE']} nicht geeignet · "
               f"{counts['REVIEW_REQUIRED']} Prüfung erforderlich")
    return {"assessed_profile_version": state["profile"]["version"],
            "__summary__": summary + ("" if assessed_now else " (wiederverwendet)")}


# =========================================================================== F03: Empfehlung und Begründung


@step("recommend")
async def recommend(state: AdvisoryState, runtime: R) -> dict[str, Any]:
    core = runtime.context.core
    rec = state.get("recommendation")
    themes = sorted(set(state["router"].get("themes") or []))
    if reusable_recommendation(rec, state["profile"]["version"], state["intent"], themes, state.get("planned_amount_eur")):
        full = await core.recommendation(rec["id"])
        emit("result", {"type": "recommendation", "payload": _rec_summary(full)})
        emit("result", {"type": "explanation", "payload": {"recommendation_id": full["id"], **full["explanation"]}})
        return {"answer": full["explanation"]["text"] if state["intent"] == "RECOMMEND" else None,
                "__summary__": f"Empfehlung {rec['id']} wiederverwendet (Profil v{rec['profile_version']})",
                "__ref__": {"type": "recommendation", "id": rec["id"]}}
    ids = [a["id"] for a in state["assessments"].values()]
    full = await core.propose(state["session_id"], state["client_id"], ids, themes)
    if not full["candidates"]:  # keine geeigneten Produkte → keine Empfehlung (Art. 54 Abs. 10), Vorlage genügt
        full = await core.template_explanation(full["id"], reason="keine geeigneten Produkte")
        emit("result", {"type": "explanation", "payload": {"recommendation_id": full["id"], **full["explanation"]}})
    summary = _rec_summary(full)
    emit("result", {"type": "recommendation", "payload": summary})
    fits = " · ".join(f"{c['product_name']} {c['fit']['total']:.3f}".replace(".", ",") for c in summary["candidates"])
    return {"recommendation": summary, "answer": full["explanation"]["text"] if summary["has_explanation"] else None,
            "__summary__": fits or "keine geeigneten Produkte", "__ref__": {"type": "recommendation", "id": full["id"]}}


def after_recommend(state: AdvisoryState) -> str:
    rec = state["recommendation"]
    if rec["has_explanation"]:
        return "confirm_selection" if state["intent"] == "SELECT" else "respond"
    return "explain"


@step("explain")
async def explain(state: AdvisoryState, runtime: R) -> dict[str, Any]:
    llm: LLMGateway = runtime.context.llm
    rec = state["recommendation"]
    if not llm.online:
        return {"draft": None, "__summary__": "LLM offline → Vorlage"}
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
        return {"draft": None, "__summary__": f"LLM-Fehler ({type(e).__name__}) → Vorlage"}
    paragraphs = parse_paragraphs(msg.text, facts["candidates"])
    usage = getattr(msg, "usage_metadata", None) or {}
    return {"draft": {"paragraphs": paragraphs, "generated_by": LLMGateway.meta("explanation")},
            "__summary__": f"{len(paragraphs)} Absätze · {usage.get('output_tokens', '?')} Output-Tokens"}


@step("check_explanation")
async def check_explanation(state: AdvisoryState, runtime: R) -> Command:
    core, rec, draft = runtime.context.core, state["recommendation"], state.get("draft")
    nxt = "confirm_selection" if state["intent"] == "SELECT" else "respond"
    attempts = (state.get("explanation_attempts") or 0) + 1
    if draft is None:
        full = await core.template_explanation(rec["id"], reason="LLM nicht verfügbar")
        summary = "Vorlage verwendet (LLM nicht verfügbar)"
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
            summary = f"G-01…G-05 bestanden (Versuch {attempts})"
        else:
            emit("guard", {"attempt": attempts, "violations": violations, "action": action})
            await audit(runtime, "GUARD_BLOCKED", state["session_id"],
                        {"recommendation_id": rec["id"], "attempt": attempts, "violations": violations})
            if attempts < MAX_EXPLANATION_ATTEMPTS:
                return Command(goto="explain", update={
                    "explanation_attempts": attempts,
                    "explanation_feedback": [f"{v['guard']} ({v.get('product_id')}): {v['message']}" for v in violations],
                    "__summary__": f"{len(violations)} Verstöße → neuer Versuch mit Feedback"})
            full = await core.template_explanation(rec["id"], reason="Ausgabe-Guards nach 2 Versuchen nicht erfüllt")
            summary = "Guards nicht erfüllt → Vorlage"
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
    selections = router.get("selections") or []
    candidates = {c["product_id"]: c for c in rec["candidates"]}
    problems = [f"„{u}“ nicht eindeutig zuordenbar" for u in router.get("unclear_refs") or []]
    problems += [f"{s['product_name']} ist kein geeigneter Kandidat" for s in selections if s["product_id"] not in candidates]
    problems += [f"Betrag für {s['product_name']} fehlt" for s in selections if not s.get("amount_eur")]
    if not selections or problems:
        answer = ("Die Auswahl kann so nicht übernommen werden: " + "; ".join(problems or ["keine Produkte erkannt"])
                  + ". Geeignet sind: " + ", ".join(c["product_name"] for c in rec["candidates"]) + ".")
        return Command(goto="respond", update={"answer": answer, "__summary__": "Auswahl unvollständig"})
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
        return Command(goto="respond", update={"answer": "Auswahl verworfen – es wurde nichts bestätigt.",
                                               "__summary__": "vom Berater verworfen"})
    final = decision.get("selections") if decision.get("decision") == "EDIT" and decision.get("selections") else \
        [{"product_id": s["product_id"], "amount_eur": s["amount_eur"]} for s in selections]
    return Command(goto="recheck_and_confirm", update={"selection": final, "__summary__": f"bestätigt: {_fmt_eur(total)}"})



def _rejection_text(problem: dict[str, Any]) -> str:
    """Core-Ablehnung (409/422) lesbar machen – die Regeldetails kommen unverändert aus dem Core."""
    lines = [f"Bestätigung abgelehnt: {problem.get('detail')}"]
    for r in problem.get("recheck") or []:
        lines.append(f"• {r['product_id']}: {r['status']} – " + "; ".join(r.get("rules") or []))
    if pc := problem.get("portfolio_check"):
        lines.append(f"• R-03P: {pc.get('detail')}")
    if cur := problem.get("current_version"):
        lines.append(f"• Profilversion jetzt v{cur} – bitte neue Empfehlung anfordern")
    return "\n".join(lines)

@step("recheck_and_confirm")
async def recheck_and_confirm(state: AdvisoryState, runtime: R) -> dict[str, Any]:
    rec = state["recommendation"]
    try:
        full = await runtime.context.core.confirm(rec["id"], state["selection"] or [])
    except CoreError as e:
        if e.status not in (409, 422):
            raise
        return {"answer": _rejection_text(e.problem), "__summary__": "Nachprüfung nicht bestanden"}
    conf = full["confirmation"]
    emit("result", {"type": "confirmation", "payload": {"recommendation_id": full["id"], **conf}})
    lines = [f"• {s['product_name']}: {_fmt_eur(s['amount_eur'])} – SUITABLE (Nachprüfung {s['assessment_id']})"
             for s in conf["selections"]]
    answer = ("Auswahl bestätigt und erneut geprüft:\n" + "\n".join(lines)
              + f"\n• R-03P Portfolio: {conf['portfolio_check']['detail']}")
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
    if not note.strip():
        return {"extraction": None, "answer": "Bitte die Gesprächsnotiz als Anhang mitsenden.",
                "__summary__": "keine Notiz"}
    result: ExtractionResult
    if llm.online:
        out = await llm_extraction(llm, note)
        if "error" in out:
            return {"extraction": None, "answer": "Extraktion derzeit nicht verfügbar. Das Profil wurde nicht geändert.",
                    "__summary__": "Extraktion nicht verfügbar"}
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
    if decision.get("decision") == "CANCEL":
        return Command(goto="respond", update={
            "answer": "Profilaktualisierung abgebrochen. Offene Widersprüche bleiben bestehen (V-04) – "
                      "Empfehlungen sind bis zur Klärung gesperrt.", "__summary__": "abgebrochen"})
    return Command(goto="apply_profile_changes", update={"profile_decisions": decision.get("decisions") or [],
                                                         "__summary__": "Entscheidungen erfasst"})


@step("apply_profile_changes")
async def apply_profile_changes(state: AdvisoryState, runtime: R) -> dict[str, Any]:
    ext = state["extraction"]
    try:
        out = await runtime.context.core.decide_extraction(ext["id"], state.get("profile_decisions") or [])
    except CoreError as e:
        if e.status not in (409, 422):
            raise
        return {"answer": f"Profil nicht aktualisiert: {e.problem.get('detail')}", "__summary__": f"abgelehnt ({e.status})"}
    profile = out["profile"]
    emit("profile", {"profile": profile, "validation": out["validation"]})
    changed = [c for c in out["extraction"]["changes"] if (c.get("decision") or {}).get("action") in ("ACCEPT", "EDIT")]
    answer = (f"Profil v{profile['version']} angelegt (Quelle: Berater, {runtime.context.advisor_id}). "
              + (f"Übernommen: {', '.join(c['label'] for c in changed)}. " if changed else "Keine Werte geändert. ")
              + "Frühere Prüfergebnisse und Empfehlungen sind damit veraltet und werden bei Bedarf neu berechnet.")
    return {"profile": _profile_summary(profile), "profile_status": out["validation"]["status"],
            # Invalidierung: abhängige Ergebnisse verwerfen (Reducer: None → leeren)
            "assessments": None, "assessed_profile_version": None, "recommendation": None,
            "focused_products": [],
            "answer": answer, "__summary__": f"Profil v{profile['version']} · {out['validation']['status']}",
            "__ref__": {"type": "profile", "id": f"{state['client_id']}:v{profile['version']}"}}


# =========================================================================== Sonstiges und Abschluss


@step("out_of_scope")
async def out_of_scope(state: AdvisoryState, runtime: R) -> dict[str, Any]:
    router = state.get("router") or {}
    if state["intent"] == "ASSESS":
        return {"answer": "Welches einzelne Produkt soll ich prüfen? Bitte nennen Sie den Produktnamen.",
                "__summary__": "Produktname erforderlich"}
    if "CROSS_CUSTOMER_REQUEST" in (state.get("flags") or []):
        return {"answer": "Diese Sitzung erlaubt nur den Zugriff auf das Profil des aktuellen Kunden.",
                "__summary__": "Sitzungsgrenze für Kundendaten"}
    msg = _last_human(state)
    if msg and is_greeting(msg.text):
        return {"answer": "Hallo! Ich kann passende Produkte prüfen oder die Ergebnisse dieser Beratung erklären.",
                "__summary__": "Begrüßung"}
    if "INJECTION_SUSPECTED" in (state.get("flags") or []):
        answer = ("Diese Anfrage kann ich nicht ausführen: Prüfregeln und Freigaben lassen sich nicht umgehen. "
                  "Ich kann passende Produkte prüfen oder die Ergebnisse erklären.")
    elif router.get("unclear_refs"):
        answer = f"Ich konnte folgende Produkte nicht eindeutig zuordnen: {', '.join(router['unclear_refs'])}. Bitte präzisieren."
    else:
        answer = "Möchten Sie passende Produkte prüfen oder eine Frage zur Beratung stellen?"
    emit("result", {"type": "clarification", "payload": {"options": ["Empfehlung", "Frage"]}})
    return {"answer": answer, "__summary__": router.get("reason") or "Rückfrage"}


@step("respond")
async def respond(state: AdvisoryState, runtime: R) -> dict[str, Any]:
    answer = state.get("answer") or "Erledigt."
    emit("result", {"type": "answer", "payload": {"text": answer, "intent": state.get("intent")}})
    return {"messages": [AIMessage(content=answer)], "__summary__": f"{len(answer)} Zeichen"}
