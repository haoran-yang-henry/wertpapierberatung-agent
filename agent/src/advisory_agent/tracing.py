"""Langfuse-Tracing (Spec §6.10): ein Client je Prozess, ein Trace je Berater-Turn, eine Sitzung je Beratung.

Aufbau eines Traces (nach https://langfuse.com/docs/observability/best-practices):

    handle-advisor-turn (agent)        Eingabe: Beraternachricht bzw. HITL-Entscheidung · Ausgabe: Antwort/Rückfrage
      advisory_graph (chain)           LangGraph-Lauf; voller State als Debug-Payload
        ingest_message → check-input (guardrail)
        route_intent → classify-intent (generation)
        assess_product ×N, recommend, explain → write-explanation (generation)
        check_explanation → check-explanation-guards (guardrail)
        qa_agent → qa-subagent (agent) → answer-question (generation), get_assessment (tool) …, check-citations

Attribute: session_id = Beratungssitzung, user_id = Berater, environment = ``LANGFUSE_TRACING_ENVIRONMENT``,
release = ``LANGFUSE_RELEASE`` oder Paketversion. Tracing blockiert das Geschäft nie: Fehler hier werden nur geloggt.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError, version
from typing import Any

from langfuse import Langfuse, propagate_attributes
from langfuse.langchain import CallbackHandler
from langfuse.span_filter import is_default_export_span
from opentelemetry.sdk.trace import ReadableSpan

from advisory_agent.config import AgentSettings
from advisory_agent.guards import mask_trace

log = logging.getLogger(__name__)

TRACE_NAME = "handle-advisor-turn"
LANGFUSE_SCOPE = "langfuse-sdk"
# Das Anthropic-SDK erzeugt eigene OTel-Spans je Request – ohne Ein-/Ausgabe und als zusätzliche Wurzel. Dieselben
# Aufrufe erfasst der LangChain-Handler vollständig (Prompt, Antwort, Thinking, Tokens, Kosten) → nicht exportieren.
ANTHROPIC_SDK_SCOPE = "com.anthropic.sdk.python"


class InlineCallbackHandler(CallbackHandler):
    """Langfuse-Handler, der inline statt im Thread-Pool läuft.

    LangChain führt synchrone Handler in asynchronen Läufen sonst in einem Executor mit kopiertem Kontext aus. Der
    Handler macht den Span eines Knotens dann nie zum aktuellen OTel-Span – eigene Observations (Guardrails) im Knoten
    landeten an der Wurzel statt unter ihrem Knoten. Inline gilt der Knoten-Span im Knoten selbst."""

    run_inline = True


@dataclass
class _State:
    client: Langfuse | None = None
    public_key: str | None = None
    hidden: frozenset[str] = frozenset()


_state = _State()


def _release() -> str:
    try:
        return f"advisory-agent@{version('advisory-agent')}"
    except PackageNotFoundError:
        return "advisory-agent@dev"


def export_span(span: ReadableSpan) -> bool:
    """Exportfilter: Langfuse-Standardfilter ohne Dubletten und ohne Framework-Interna.

    Ausgeblendet werden nur Blatt-Spans (Verzweigungsfunktionen der bedingten Kanten), damit kein Kind seinen
    Elternknoten verliert."""
    if not is_default_export_span(span):
        return False
    scope = span.instrumentation_scope.name if span.instrumentation_scope else ""
    if scope == ANTHROPIC_SDK_SCOPE:
        return False
    if scope == LANGFUSE_SCOPE and span.name in _state.hidden:
        return False
    return True


def init(settings: AgentSettings, hidden_spans: Iterable[str] = (), **client_kw: Any) -> bool:
    """Einmal je Prozess (Lifespan). ``hidden_spans``: Namen von Blatt-Spans ohne Aussage (Verzweigungsfunktionen)."""
    if _state.client is not None or not settings.langfuse_enabled or settings.langfuse_secret_key is None:
        return _state.client is not None
    try:
        _state.hidden = frozenset(hidden_spans)
        _state.client = Langfuse(public_key=settings.langfuse_public_key,
                                 secret_key=settings.langfuse_secret_key.get_secret_value(),
                                 base_url=settings.langfuse_base_url, release=os.environ.get("LANGFUSE_RELEASE") or _release(),
                                 mask=mask_trace, should_export_span=export_span, **client_kw)
        _state.public_key = settings.langfuse_public_key
    except Exception as e:  # noqa: BLE001 – Tracing darf das Geschäft nie blockieren (Spec §6.10)
        log.warning("Langfuse nicht verfügbar: %s", e)
        _state.client = None
    return _state.client is not None


def enabled() -> bool:
    return _state.client is not None


def shutdown() -> None:
    """Puffer leeren und Exporter beenden (Lifespan-Ende)."""
    client, _state.client = _state.client, None
    if client is not None:
        try:
            client.shutdown()
        except Exception as e:  # noqa: BLE001
            log.warning("Langfuse-Shutdown fehlgeschlagen: %s", e)


def flush() -> None:
    """Gepufferte Spans sofort senden (Skripte, Tests). Im laufenden Dienst nicht nötig: Export im Hintergrund."""
    if _state.client is not None:
        _state.client.flush()


def callback_handler() -> InlineCallbackHandler | None:
    return InlineCallbackHandler(public_key=_state.public_key) if _state.client is not None else None


def trace_url(trace_id: str | None) -> str | None:
    """Link in die Langfuse-UI. Beim ersten Aufruf ein synchroner API-Aufruf (Projekt-ID) → im Thread aufrufen."""
    if not trace_id or _state.client is None:
        return None
    try:
        return _state.client.get_trace_url(trace_id=trace_id)
    except Exception:  # noqa: BLE001
        return None


def prefetch_project() -> None:
    """Projekt-ID beim Start holen, damit der Trace-Link am Laufende ohne Netzaufruf entsteht."""
    trace_url("0" * 32)


class _NoObservation:
    trace_id: str | None = None

    def update(self, **_: Any) -> _NoObservation:
        return self


@dataclass
class Turn:
    """Wurzel-Observation eines Berater-Turns. Ihre Ein-/Ausgabe ist die Ein-/Ausgabe des Traces."""

    observation: Any = None

    @property
    def trace_id(self) -> str | None:
        return getattr(self.observation, "trace_id", None)

    def finish(self, *, status: str, output: Any, metadata: dict[str, Any], error: str | None = None) -> None:
        if self.observation is None:
            return
        try:
            extra = {"level": "ERROR", "status_message": error} if error else {}
            self.observation.update(output=output, metadata={"status": status, **metadata}, **extra)
        except Exception as e:  # noqa: BLE001
            log.warning("Langfuse-Trace nicht abgeschlossen: %s", e)


@contextmanager
def turn(*, session_id: str, user_id: str, run_id: str, kind: str, input: Any) -> Iterator[Turn]:
    """Ein Trace je Turn: Wurzel ``handle-advisor-turn`` (agent); Sitzung, Berater und Lauf werden an alle
    Observations des Turns propagiert. Ohne Tracing ein No-op."""
    client = _state.client
    if client is None:
        yield Turn()
        return
    stack = ExitStack()
    try:
        stack.enter_context(propagate_attributes(session_id=session_id, user_id=user_id, trace_name=TRACE_NAME,
                                                 metadata={"run_id": run_id, "run_kind": kind}))
        root = stack.enter_context(client.start_as_current_observation(as_type="agent", name=TRACE_NAME, input=input))
    except Exception as e:  # noqa: BLE001
        log.warning("Langfuse-Trace nicht gestartet: %s", e)
        stack.close()
        yield Turn()
        return
    with stack:
        yield Turn(root)


@contextmanager
def observation(as_type: str, name: str, *, input: Any) -> Iterator[Any]:
    """Observation unter dem aktuellen Span (``update(output=…, level=…)`` im Block). Ohne Tracing No-op."""
    client = _state.client
    if client is None:
        yield _NoObservation()
        return
    stack = ExitStack()
    try:
        obs = stack.enter_context(client.start_as_current_observation(as_type=as_type, name=name, input=input))
    except Exception as e:  # noqa: BLE001
        log.warning("Observation %s (%s) nicht gestartet: %s", name, as_type, e)
        stack.close()
        yield _NoObservation()
        return
    with stack:
        yield obs


def guardrail(name: str, *, input: Any) -> Any:
    """Guardrail-Observation unter dem aktuellen Knoten."""
    return observation("guardrail", name, input=input)


def tool(name: str, *, input: Any) -> Any:
    """Tool-Aufruf (hier: MCP ``tools/call``) als Observation."""
    return observation("tool", name, input=input)


def flagged(message: str) -> dict[str, str]:
    """Level für eine Guardrail, die angeschlagen hat (im Trace filterbar)."""
    return {"level": "WARNING", "status_message": message}
