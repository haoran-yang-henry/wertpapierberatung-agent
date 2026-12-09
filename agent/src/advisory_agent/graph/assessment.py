"""Eigenständige Geeignetheitsprüfung eines ausgewählten Produkts."""

from __future__ import annotations

import asyncio
import json
import logging

from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.runtime import Runtime
from langgraph.types import interrupt
from pydantic import BaseModel, Field

from advisory_agent.graph.events import audit, emit, step
from advisory_agent.graph.state import AdvisoryState, AgentContext
from advisory_agent.i18n import lang_of, tr
from advisory_agent.llm import LLMGateway, parse_structured, task_prompt

ASSESSMENT_STEPS = ["research_assessment", "run_assessment", "explain_assessment", "confirm_assessment"]
R = Runtime[AgentContext]
log = logging.getLogger(__name__)


class AssessmentExplanation(BaseModel):
    rule_order: list[str] = Field(description="Regel-IDs in der Reihenfolge der Erläuterung")


def _rule_sentence(rule: dict) -> str:
    """Satz der Erläuterung. Sie bleibt in jeder Oberflächensprache deutsch: Sie gehört zur Prüfungsdokumentation und
    zitiert Kriterien und Details aus dem Core."""
    phrasing = {
        ("R-01", "FAIL"): "Das Produkt überschreitet das zulässige Risikoniveau des Kunden.",
        ("R-02", "PASS"): "Der Anlagehorizont passt.",
        ("R-02", "FAIL"): "Die empfohlene Haltedauer überschreitet den Anlagehorizont.",
    }
    return phrasing.get((rule["rule_id"], rule["outcome"])) or f"{rule['criterion']}: {rule['detail'].rstrip('.')}."


@step("research_assessment")
async def research_assessment(state: AdvisoryState, runtime: R) -> dict:
    core = runtime.context.core
    rankings = await asyncio.gather(
        core.search_regulations("Risikotoleranz Risikoklassen SRI Anlageziele Art. 54", 3),
        core.search_regulations("Anlagehorizont Mindesthaltedauer Haltedauer Kap. 3.3", 3),
    )
    sources = list({hit["id"]: hit for ranking in rankings for hit in ranking}.values())
    return {"standalone_assessment": {"sources": sources},
            "__summary__": tr(lang_of(state), f"{len(sources)} Fundstellen", f"{len(sources)} references")}


@step("run_assessment")
async def run_assessment(state: AdvisoryState, runtime: R) -> dict:
    [assessment] = await runtime.context.core.assess(state["client_id"], state["router"]["product_ids"],
                                                     state["planned_amount_eur"], state["session_id"], purpose="ASSESSMENT")
    return {"standalone_assessment": {**state["standalone_assessment"], "assessment": assessment}, "__summary__": assessment["status"],
            "__ref__": {"type": "assessment", "id": assessment["id"]}}


@step("explain_assessment")
async def explain_assessment(state: AdvisoryState, runtime: R) -> dict:
    case = state["standalone_assessment"]
    assessment = case["assessment"]
    focus = [rule for rule in assessment["criteria"]
             if rule["rule_id"] in ("R-01", "R-02") or rule["outcome"] != "PASS"]
    sentences = {rule["rule_id"]: _rule_sentence(rule) for rule in focus}
    order = list(sentences)
    model = "Vorlage"
    llm = runtime.context.llm
    if llm.online and order:
        try:
            result = await llm.structured("assessment_explanation", AssessmentExplanation).ainvoke([
                SystemMessage(task_prompt("assessment_explanation")),
                HumanMessage(json.dumps({"status": assessment["status"], "criteria": focus, "sources": case["sources"]},
                                        ensure_ascii=False)),
            ])
            proposed = parse_structured(result, AssessmentExplanation).rule_order
            if sorted(proposed) != sorted(order):
                raise ValueError("Unvollständige oder unbekannte Regel-IDs")
            order = proposed
            model = LLMGateway.meta("assessment_explanation")["model"]
        except Exception as exc:
            log.warning("Eignungsprüfung nutzt Vorlage: %s", type(exc).__name__)
    text = " ".join(sentences[rule_id] for rule_id in order)
    # Die Karte zeigt die Kundenwerte, gegen die der Core geprüft hat (R-01/R-02), nicht das in
    # load_context geladene Profil: Ändert eine andere Sitzung das Profil dazwischen, bleiben Karte,
    # Regeln und Erläuterung trotzdem ein Stand.
    checked = {rule["rule_id"]: rule.get("expected") for rule in assessment["criteria"]}
    case = {**case, "explanation": text, "model": model, "risk_profile": checked.get("R-01"),
            "horizon_years": checked.get("R-02")}
    emit("result", {"type": "standalone_assessment", "payload": case})
    return {"standalone_assessment": case, "__summary__": model}


@step("confirm_assessment")
async def confirm_assessment(state: AdvisoryState, runtime: R) -> dict:
    case = state["standalone_assessment"]
    assessment = case["assessment"]
    decision = interrupt({"kind": "confirm_assessment", "assessment_id": assessment["id"],
                          "product_name": assessment["product_name"], "status": assessment["status"]})
    await audit(runtime, "HITL_DECIDED", state["session_id"],
                {**decision, "kind": "confirm_assessment", "assessment_id": assessment["id"],
                 "advisor_id": runtime.context.advisor_id})
    lang = lang_of(state)
    if decision.get("decision") == "CANCEL":
        return {"answer": tr(lang, "Die Prüfung bleibt ohne Beraterbestätigung gespeichert.",
                             "The assessment remains saved without advisor confirmation."),
                "__summary__": tr(lang, "Nicht bestätigt", "Not confirmed")}
    review = await runtime.context.core.review_assessment(assessment["id"], state["session_id"])
    case = {**case, "review": review}
    emit("result", {"type": "standalone_assessment", "payload": case})
    return {"standalone_assessment": case,
            "answer": tr(lang, "Die Prüfung wurde bestätigt und im Audit dokumentiert.",
                         "The assessment was confirmed and recorded in the audit trail."),
            "__summary__": tr(lang, "Prüfergebnis bestätigt", "Assessment confirmed")}
