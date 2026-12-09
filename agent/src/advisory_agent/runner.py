"""Übersetzt LangGraph-Streams in das SSE-Protokoll v1 (Spec §6.9) und hängt Langfuse-Tracing an."""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from fastapi.sse import ServerSentEvent
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.graph import END
from langgraph.types import Command

from advisory_agent import tracing
from advisory_agent.config import AgentSettings
from advisory_agent.core_client import CoreError
from advisory_agent.graph.state import AgentContext
from advisory_agent.guards import redact
from advisory_agent.i18n import lang_of, tr

log = logging.getLogger(__name__)
TOKEN_NODES = {"explain": "explain", "qa_agent": "qa_agent"}  # Knoten, deren Modelltext live gestreamt wird
TRACE_FIELDS = {
    "plan": ("intent", "confidence", "router_model", "steps"),
    "step_started": ("step_id", "node", "label", "component"),
    "step_completed": ("step_id", "node", "label", "component", "duration_ms", "data_ref"),
}

RETRYABLE_STATUS = frozenset({408, 425, 429})


def rejected_by_core(e: Exception) -> bool:
    """Fachliche Ablehnung (4xx außer Zeitüberschreitung/Drosselung): Eine Wiederholung ändert nichts."""
    return isinstance(e, CoreError) and 400 <= e.status < 500 and e.status not in RETRYABLE_STATUS


def turn_input(payload: dict[str, Any] | Command | None) -> dict[str, Any]:
    """Trace-Eingabe: was der Berater in diesem Turn beigetragen hat – nicht der rohe Graph-State."""
    if payload is None:
        return {"recover": "Fortsetzen ab dem letzten Checkpoint"}
    if isinstance(payload, Command):
        resume = payload.resume
        if isinstance(resume, dict) and "decision" not in resume:  # API: {interrupt_id: Entscheidung}
            decisions = list(resume.values())
            return {"decision": decisions[0] if len(decisions) == 1 else decisions}
        return {"decision": resume}
    message = next((m.text for m in payload.get("messages") or [] if isinstance(m, HumanMessage)), "")
    return {"message": message, **({"attachment": payload["attachment"]} if payload.get("attachment") else {})}


def turn_brief(payload: dict[str, Any] | Command | None) -> dict[str, Any]:
    """Beitrag des Beraters für den Gesprächsverlauf: wie ``turn_input``, die Notiz aber nur als Vorschau."""
    brief = turn_input(payload)
    if attachment := brief.get("attachment"):
        text = attachment.get("text") or ""
        brief["attachment"] = {"type": attachment.get("type", "note"), "chars": len(text), "preview": text[:280]}
    return brief


@dataclass
class TurnRecord:
    """Sammelt aus dem Stream, was die Trace-Ausgabe braucht: Antwort, offene Bestätigung oder Fehler."""

    intent: str | None = None
    plan: list[str] = field(default_factory=list)
    answer: str | None = None
    interrupts: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None

    def observe(self, event: str, data: dict[str, Any]) -> None:
        if event == "plan":
            self.intent, self.plan = data.get("intent"), [s["id"] for s in data.get("steps") or []]
        elif event == "result" and data.get("type") == "answer":
            self.answer = data["payload"]["text"]

    def output(self) -> dict[str, Any]:
        if self.error:
            return {"error": self.error}
        if self.interrupts:
            return {"awaiting_confirmation": self.interrupts[0] if len(self.interrupts) == 1 else self.interrupts}
        return {"answer": self.answer}


class AgentRunner:
    def __init__(self, graph: Any, ctx: AgentContext, settings: AgentSettings) -> None:
        self.graph, self.ctx, self.settings = graph, ctx, settings

    async def audit_run(self, event_type: str, session_id: str, payload: dict[str, Any]) -> int | None:
        try:
            record = await self.ctx.core.agent_event(event_type, session_id, payload)
            return record["seq"]
        except Exception:
            log.warning("Agent-Lauf konnte nicht im Audit erfasst werden", exc_info=True)
            return None

    def config(self, session_id: str, callbacks: list[Any]) -> dict[str, Any]:
        # Sitzung, Berater und Trace-Name setzt tracing.turn() für alle Observations des Turns
        return {"configurable": {"thread_id": session_id}, "callbacks": callbacks}

    async def message_input(self, session_id: str, text: str, attachment: dict[str, Any] | None,
                            lang: str = "de") -> dict[str, Any]:
        session = await self.ctx.core.session(session_id)
        redactions: list[str] = []
        text = redact(text, redactions)
        if attachment and isinstance(attachment.get("text"), str):
            attachment = {**attachment, "text": redact(attachment["text"], redactions)}
        return {"session_id": session_id, "client_id": session["client_id"],
                "planned_amount_eur": session.get("planned_amount_eur"),
                "messages": [HumanMessage(content=text or ("Gesprächsnotiz auswerten" if attachment else ""))],
                "attachment": attachment, "input_redactions": redactions, "lang": lang}

    async def run_lang(self, session_id: str, payload: dict[str, Any] | Command | None) -> str:
        """Sprache des Laufs: aus der Nachricht bzw. der Fortsetzung, beim Wiederaufnehmen aus dem Checkpoint."""
        if isinstance(payload, dict):
            return lang_of(payload)
        if isinstance(payload, Command) and isinstance(payload.update, dict) and "lang" in payload.update:
            return lang_of(payload.update)
        try:
            return lang_of((await self.graph.aget_state({"configurable": {"thread_id": session_id}})).values)
        except Exception:  # noqa: BLE001 – nur für Fehlermeldungen; Deutsch genügt als Rückfall
            return "de"

    async def close_rejected_run(self, session_id: str) -> bool:
        """Offene Knoten verwerfen, nachdem der Core einen Schritt fachlich abgelehnt hat (4xx).

        „Fortsetzen“ bekäme dieselbe gespeicherte Ablehnung zurück (gleicher Idempotency-Key), neue Nachrichten wären
        wegen der offenen Knoten gesperrt – die Sitzung säße fest. Der Core hat nichts geändert, also ist nichts
        nachzutragen. Bereits beendete parallele Zweige (z. B. andere Produktprüfungen) übernimmt LangGraph."""
        try:
            await self.graph.aupdate_state({"configurable": {"thread_id": session_id}}, None, as_node=END)
        except Exception:  # noqa: BLE001
            log.exception("Offene Knoten nach Ablehnung durch den Core nicht verworfen")
            return False
        return True

    async def run(self, session_id: str, payload: dict[str, Any] | Command | None,
                  run_id: str | None = None) -> AsyncIterator[ServerSentEvent]:
        """payload: neue Nachricht, ``Command(resume=…)`` nach HITL oder ``None`` = ab letztem Checkpoint fortsetzen."""
        run_id = run_id or f"run-{uuid.uuid4().hex[:8]}"
        run_kind = "resume" if isinstance(payload, Command) else "recover" if payload is None else "message"
        lang = await self.run_lang(session_id, payload)
        handler = tracing.callback_handler()
        start = {
            "run_id": run_id, "session_id": session_id, "resume": run_kind == "resume", "recover": run_kind == "recover",
            "llm_online": self.ctx.llm.online, "tracing": handler is not None,
        }
        await self.audit_run("AGENT_RUN_STARTED", session_id, start)
        yield ServerSentEvent(event="run_started", data={**start, "input": turn_brief(payload),
                                                         "started_at": datetime.now(UTC).isoformat()})
        status, record = "COMPLETED", TurnRecord()
        steps = []
        with tracing.turn(session_id=session_id, user_id=self.ctx.advisor_id, run_id=run_id, kind=run_kind,
                          input=turn_input(payload)) as turn:
            try:
                async for part in self.graph.astream(
                        payload, self.config(session_id, [handler] if handler else []), context=self.ctx,
                        stream_mode=["updates", "messages", "custom"], subgraphs=True, version="v2"):
                    kind, data = part["type"], part["data"]
                    if kind == "custom" and isinstance(data, dict) and "event" in data:
                        event, event_data = data["event"], data["data"]
                        record.observe(event, event_data)
                        if fields := TRACE_FIELDS.get(event):
                            steps.append({"event": event, "data": {key: event_data[key] for key in fields}})
                        yield ServerSentEvent(event=event, data=event_data)
                    elif kind == "messages":
                        chunk, meta = data
                        node = TOKEN_NODES.get(meta.get("langgraph_node", ""))
                        if node and isinstance(chunk, AIMessage):
                            text = chunk.text
                            if text:
                                yield ServerSentEvent(event="token", data={"text": text, "node": node})
                    elif kind == "updates" and isinstance(data, dict) and "__interrupt__" in data:
                        for intr in data["__interrupt__"]:
                            record.interrupts.append(intr.value)
                            await self.audit_run("HITL_REQUESTED", session_id, {"run_id": run_id,
                                "interrupt_id": intr.id, "kind": intr.value["kind"], "advisor_id": self.ctx.advisor_id})
                            yield ServerSentEvent(event="interrupt", data={"interrupt_id": intr.id, **intr.value})
            except Exception as e:  # noqa: BLE001
                log.exception("Agent-Lauf fehlgeschlagen")
                status = "FAILED"
                problem = getattr(e, "problem", None) or {}
                record.error = problem.get("detail") or f"{type(e).__name__}: {e}"
                closed = rejected_by_core(e) and await self.close_rejected_run(session_id)
                detail = problem.get("detail")
                yield ServerSentEvent(event="error", data={
                    "type": "https://advisory.example/problems/agent-error", "title": tr(lang, "Agent-Fehler", "Agent error"),
                    "status": getattr(e, "status", 500), "detail": detail or tr(lang, "Der Lauf wurde beendet.",
                                                                                 "The run was stopped."),
                    **problem, "recoverable": not closed,
                    **({"detail": tr(lang, f"{detail or 'Abgelehnt'} – der Schritt wurde nicht ausgeführt; neue Anfragen "
                                           "sind möglich.",
                                     f"{detail or 'Rejected'} – the step was not executed; new requests are possible.")}
                       if closed else {})})
            if record.interrupts and status == "COMPLETED":
                status = "INTERRUPTED"
            turn.finish(status=status, output=record.output(), error=record.error,
                        metadata={k: v for k, v in {"intent": record.intent, "plan": record.plan}.items() if v})
        trace_id = turn.trace_id
        trace_url = await asyncio.to_thread(tracing.trace_url, trace_id) if trace_id else None
        audit_seq = await self.audit_run("AGENT_RUN_FAILED" if status == "FAILED" else "AGENT_RUN_COMPLETED",
                                         session_id, {**start, "status": status, "trace_id": trace_id,
                                                      "trace_url": trace_url, "steps": steps})
        yield ServerSentEvent(event="run_completed", data={
            "run_id": run_id, "status": status, "audit_seq": audit_seq, "trace_id": trace_id, "trace_url": trace_url})

    async def snapshot(self, session_id: str) -> dict[str, Any]:
        st = await self.graph.aget_state({"configurable": {"thread_id": session_id}})
        values = dict(st.values or {})
        messages = [{"role": "advisor" if isinstance(m, HumanMessage) else "agent", "text": m.text}
                    for m in values.pop("messages", [])]
        values.pop("attachment", None)
        return {"values": values, "messages": messages, "next": list(st.next),
                "interrupts": [{"interrupt_id": i.id, **i.value} for i in st.interrupts]}

    async def session_results(self, session_id: str, values: dict[str, Any], profile_version: int) -> dict[str, Any]:
        results: dict[str, Any] = {}
        if (case := values.get("standalone_assessment")) and case.get("explanation") and case["assessment"]["profile_version"] == profile_version:
            results["standalone_assessment"] = case
        if extraction := values.get("extraction"):
            try:
                full = await self.ctx.core.extraction(extraction["id"])
            except CoreError as exc:
                if exc.status != 404:
                    raise
            else:
                if full["session_id"] == session_id:
                    results["extraction"] = full
        assessments = [a for a in (values.get("assessments") or {}).values() if a["profile_version"] == profile_version]
        if assessments:
            results["assessment_set"] = {"profile_version": profile_version, "assessments": assessments,
                                         "amount_eur": values.get("planned_amount_eur")}
        recommendation = values.get("recommendation")
        if recommendation and recommendation["profile_version"] == profile_version:
            try:
                full = await self.ctx.core.recommendation(recommendation["id"])
            except CoreError as exc:
                if exc.status != 404:
                    raise
            else:
                if full["session_id"] == session_id:
                    results["recommendation"] = recommendation
                    for kind in ("explanation", "confirmation"):
                        if full.get(kind):
                            results[kind] = full[kind]
        return results
