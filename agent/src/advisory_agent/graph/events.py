"""Schritt-Ereignisse für das SSE-Protokoll v1 (Spec §6.9) über LangGraphs Custom-Stream."""

from __future__ import annotations

import functools
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from langgraph.config import get_config, get_stream_writer
from langgraph.types import Command

from advisory_agent.core_client import WRITE_SCOPE, WriteScope

log = logging.getLogger(__name__)


async def audit(rt: Any, event_type: str, session_id: str | None, payload: dict[str, Any]) -> None:
    """Agent-Ereignisse in die fachliche Hash-Kette des Core schreiben (best effort, blockiert nie den Lauf)."""
    try:
        await rt.context.core.agent_event(event_type, session_id, payload)
    except Exception as e:  # noqa: BLE001
        log.warning("Audit-Ereignis %s nicht geschrieben: %s", event_type, e)

# Komponenten entsprechen den Kästen der Architekturfolie (PPT S. 7)
NODE_META: dict[str, tuple[str, str]] = {
    "ingest_message": ("Eingabe prüfen (PII, Injection)", "agent"),
    "route_intent": ("Anliegen erkennen", "llm"),
    "load_context": ("Kundenprofil laden und validieren", "f01"),
    "plan_assessments": ("Vorbedingungen prüfen", "agent"),
    "assess_product": ("Geeignetheit prüfen", "f02"),
    "collect_assessments": ("Prüfergebnisse zusammenführen", "f02"),
    "recommend": ("Produktrecherche und Fit-Score", "f03"),
    "explain": ("Begründung formulieren", "llm"),
    "check_explanation": ("Ausgabe-Guards prüfen", "f03"),
    "confirm_selection": ("Auswahl bestätigen (Berater)", "ui"),
    "recheck_and_confirm": ("Nachprüfung und Bestätigung", "f02"),
    "extract_profile": ("Notiz auswerten", "llm"),
    "confirm_profile": ("Änderungen bestätigen (Berater)", "ui"),
    "apply_profile_changes": ("Neue Profilversion anlegen", "f01"),
    "research_assessment": ("Quellen zu Risiko und Anlagehorizont recherchieren", "knowledge"),
    "run_assessment": ("Geeignetheitsregeln anwenden", "f02"),
    "explain_assessment": ("Prüfergebnis erklären", "llm"),
    "confirm_assessment": ("Prüfergebnis bestätigen (Berater)", "ui"),
    "qa_agent": ("Rückfrage beantworten (Q&A-Agent)", "tools"),
    "out_of_scope": ("Rückfrage an den Berater", "agent"),
    "profile_blocked": ("Profil unzureichend", "f01"),
    "respond": ("Antwort und Audit", "audit"),
}
NODE_EN: dict[str, str] = {
    "ingest_message": "Check input (PII, injection)",
    "route_intent": "Detect intent",
    "load_context": "Load and validate client profile",
    "plan_assessments": "Check preconditions",
    "assess_product": "Check suitability",
    "collect_assessments": "Merge assessment results",
    "recommend": "Product research and fit score",
    "explain": "Write rationale",
    "check_explanation": "Check output guards",
    "confirm_selection": "Confirm selection (advisor)",
    "recheck_and_confirm": "Re-check and confirmation",
    "extract_profile": "Analyse note",
    "confirm_profile": "Confirm changes (advisor)",
    "apply_profile_changes": "Create new profile version",
    "research_assessment": "Research sources on risk and investment horizon",
    "run_assessment": "Apply suitability rules",
    "explain_assessment": "Explain assessment result",
    "confirm_assessment": "Confirm assessment (advisor)",
    "qa_agent": "Answer question (Q&A agent)",
    "out_of_scope": "Clarifying question to the advisor",
    "profile_blocked": "Profile insufficient",
    "respond": "Answer and audit",
}


def node_label(name: str, lang: str | None = "de") -> str:
    return NODE_EN[name] if lang == "en" else NODE_META[name][0]


def emit(event: str, data: dict[str, Any]) -> None:
    try:
        get_stream_writer()({"event": event, "data": data})
    except RuntimeError:  # außerhalb eines Graph-Laufs (z. B. Unit-Test einer Funktion)
        pass


def _write_scope() -> WriteScope | None:
    """``thread_id`` + ``checkpoint_ns`` (``knoten:task-id``) der aktuellen Knotenausführung."""
    try:
        conf = get_config().get("configurable", {})
    except RuntimeError:  # außerhalb eines Graph-Laufs
        return None
    thread, ns = conf.get("thread_id"), conf.get("checkpoint_ns")
    return WriteScope(f"{thread}:{ns}") if thread and ns else None


def step(name: str) -> Callable[[Callable[..., Awaitable[Any]]], Callable[..., Awaitable[Any]]]:
    """Dekorator: step_started/step_completed mit Dauer und Zusammenfassung (`__summary__`, `__ref__` im Update).
    Die Beschriftung folgt der Sprache des Turns (``lang`` im State bzw. in der Send-Nutzlast)."""
    component = NODE_META[name][1]

    def deco(fn: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        @functools.wraps(fn)
        async def wrapper(state: Any, runtime: Any) -> Any:
            label = node_label(name, state.get("lang") if isinstance(state, dict) else None)
            base = {"step_id": name, "node": name, "label": label, "component": component}
            if isinstance(state, dict) and "product_id" in state and "messages" not in state:
                base["step_id"] = f"{name}:{state['product_id']}"
                base["label"] = f"{label}: {state['product_id']}"
            emit("step_started", base)
            t0 = time.perf_counter()
            token = WRITE_SCOPE.set(_write_scope())
            try:
                out = await fn(state, runtime)
            finally:
                WRITE_SCOPE.reset(token)
            update = out.update if isinstance(out, Command) else out
            summary = ref = None
            if isinstance(update, dict):
                summary, ref = update.pop("__summary__", None), update.pop("__ref__", None)
            emit("step_completed", {**base, "duration_ms": round((time.perf_counter() - t0) * 1000),
                                    "summary": summary, "data_ref": ref})
            return out
        return wrapper
    return deco
