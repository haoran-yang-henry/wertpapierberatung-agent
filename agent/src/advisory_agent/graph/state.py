"""Graph-State: nur IDs und kompakte Zusammenfassungen. Fachobjekte liegen im Advisory Core."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Any, TypedDict

from langchain_core.messages import AnyMessage
from langgraph.graph.message import add_messages

from advisory_agent.core_client import CoreClient
from advisory_agent.llm import LLMGateway
from advisory_agent.mcp_tools import McpToolbox


def merge_assessments(left: dict[str, Any] | None, right: dict[str, Any] | None) -> dict[str, Any]:
    """Reducer für den Send-Fan-out: Teilergebnisse je Produkt zusammenführen; None setzt zurück (Invalidierung)."""
    if right is None:
        return {}
    return {**(left or {}), **right}


class AdvisoryState(TypedDict, total=False):
    # Sitzung (bei jedem Turn vom Runner gesetzt)
    session_id: str
    client_id: str
    planned_amount_eur: float | None
    lang: str  # Sprache des Turns (de|en) für Antworten und Schrittbeschriftungen, siehe i18n.py
    messages: Annotated[list[AnyMessage], add_messages]
    attachment: dict[str, Any] | None
    standalone_assessment: dict[str, Any] | None
    # Turn
    input_redactions: list[str]
    flags: list[str]
    intent: str
    router: dict[str, Any]
    focused_products: list[str]
    answer: str | None
    result_refs: list[dict[str, str]]
    # Vorbedingungen (über Turns wiederverwendet, bei Profiländerung invalidiert)
    profile: dict[str, Any] | None
    profile_status: str | None
    assessments: Annotated[dict[str, Any], merge_assessments]
    assessed_profile_version: int | None
    pending_products: list[str]
    recommendation: dict[str, Any] | None
    # Begründung
    draft: dict[str, Any] | None
    explanation_attempts: int
    explanation_feedback: list[str]
    # HITL
    extraction: dict[str, Any] | None
    selection: list[dict[str, Any]] | None
    profile_decisions: list[dict[str, Any]] | None


class AssessTask(TypedDict):
    """Payload eines Send("assess_product", …) – ein Produkt je paralleler Ausführung."""

    product_id: str
    client_id: str
    session_id: str
    amount_eur: float | None
    lang: str


@dataclass
class AgentContext:
    """Laufzeitkontext (LangGraph Runtime): Abhängigkeiten statt globaler Singletons."""

    core: CoreClient
    llm: LLMGateway
    advisor_id: str = "B-001"
    product_ids: list[str] | None = None  # Cache der Katalog-IDs
    mcp: McpToolbox | None = None  # lesende Tools für den Q&A-Agenten (MCP-Server „advisory-core“)
