"""LangGraph-Ansicht für das Berater-Cockpit: Knoten und Kanten aus dem kompilierten Graphen plus Fachzuordnung.

Die Topologie stammt aus ``graph.get_graph()`` – die UI zeigt also immer den Graphen, der tatsächlich läuft. Ergänzt
werden nur Darstellungsdaten:

* ``kind``: Art des Schritts wie auf PPT S. 5/7 – KI (LLM), KI-Agent mit Tools, deterministische Fachlogik im Core,
  Recherche (Retrieval), Berater (Human-in-the-Loop) oder Orchestrierung.
* ``tech``: eingesetzte Technik; Modelle und Prompt-Versionen kommen aus ``llm.TASKS``.
* ``pos``: Rasterposition (Spalte, Zeile); ``LANES`` fasst Knoten zu Fachsträngen zusammen (F01, F02 → F03,
  F02-Einzelprüfung, Rückfragen). Ein Test stellt sicher, dass jeder Knoten des Graphen eine Position hat.
"""

from __future__ import annotations

from typing import Any

from advisory_agent.graph.events import NODE_META
from advisory_agent.llm import TASKS

START, END = "__start__", "__end__"

KINDS = {
    "llm": "KI · LLM",
    "agent": "KI-Agent · Tools",
    "rule": "Fachlogik · Core",
    "retrieval": "Recherche · RAG",
    "hitl": "Berater · HITL",
    "flow": "Orchestrierung",
}
_KIND_BY_COMPONENT = {"llm": "llm", "tools": "agent", "knowledge": "retrieval", "ui": "hitl",
                      "f01": "rule", "f02": "rule", "f03": "rule", "agent": "flow", "audit": "flow"}

SHORT = {
    START: "Start", END: "Ende",
    "ingest_message": "Eingabe prüfen", "route_intent": "Anliegen erkennen", "load_context": "Profil laden",
    "out_of_scope": "Rückfrage", "profile_blocked": "Profil blockiert",
    "extract_profile": "Notiz auswerten", "confirm_profile": "Änderungen", "apply_profile_changes": "Profil v+1",
    "plan_assessments": "Prüfplan", "assess_product": "Regeln je Produkt", "collect_assessments": "Ergebnisse",
    "recommend": "Ranking", "explain": "Begründen", "check_explanation": "Guards G-01…05",
    "confirm_selection": "Auswahl", "recheck_and_confirm": "Nachprüfung",
    "research_assessment": "Quellen suchen", "run_assessment": "Regeln prüfen", "explain_assessment": "Erklären",
    "confirm_assessment": "Freigabe", "qa_agent": "Research-Agent", "respond": "Antwort + Audit",
}

# Spalte 1 trägt den Hauptpfad: Eingang oben, F02 → F03 darunter, Antwort unten. Links F01 und Rückfragen, rechts die
# Einzelprüfung (PPT S. 8) und die Sonderfälle direkt neben dem Router.
POSITIONS: dict[str, tuple[float, float]] = {
    START: (1, 0), "ingest_message": (1, 1), "route_intent": (1, 2), "load_context": (1, 3),
    "out_of_scope": (2, 2), "profile_blocked": (2, 3),
    "extract_profile": (0, 4.6), "confirm_profile": (0, 5.6), "apply_profile_changes": (0, 6.6),
    "qa_agent": (0, 8.5),
    "plan_assessments": (1, 4.6), "assess_product": (1, 5.6), "collect_assessments": (1, 6.6), "recommend": (1, 7.6),
    "explain": (1, 8.6), "check_explanation": (1, 9.6), "confirm_selection": (1, 10.6), "recheck_and_confirm": (1, 11.6),
    "research_assessment": (2, 4.6), "run_assessment": (2, 5.6), "explain_assessment": (2, 6.6),
    "confirm_assessment": (2, 7.6),
    "respond": (1, 12.9), END: (1, 13.9),
}

LANES = [
    {"col": 0, "rows": [3.95, 7.45], "title": "F01 Kundenanalyse", "subtitle": "Notiz → Profilvorschlag → Berater → Profilversion"},
    {"col": 0, "rows": [7.85, 9.4], "title": "Rückfragen", "subtitle": "Research-Agent mit Tools auf Core-Daten"},
    {"col": 1, "rows": [3.95, 12.45], "title": "F02 → F03 Empfehlung", "subtitle": "Prüfen → Ranking → Begründung → Auswahl"},
    {"col": 2, "rows": [3.95, 8.5], "title": "F02 Einzelprüfung", "subtitle": "Recherche → Regeln → Erklärung → Freigabe"},
]


def _model(task: str) -> str:
    spec = TASKS[task]
    family, *version = spec.model.removeprefix("claude-").split("-")
    return f"Claude {family.capitalize()} {'.'.join(version)} · Prompt {spec.prompt}"


def tech() -> dict[str, str]:
    return {
        "ingest_message": "Eingabe-Guards: Länge, PII-Schwärzung, Injection-Heuristik – deterministisch",
        "route_intent": f"{_model('router')} · Structured Output · Fallback: Schlüsselwort-Regeln",
        "load_context": "Core F01 · Profil laden, Validierung V-01…V-04 (Schema und Regeln)",
        "profile_blocked": "Core F01 · unvollständiges Profil blockiert die Beratung",
        "out_of_scope": "Rückfrage oder Begrüßung – regelbasiert, ohne LLM",
        "extract_profile": f"{_model('extraction')} · Structured Output mit Beleg je Feld",
        "confirm_profile": "LangGraph interrupt() · Checkpoint · Berater entscheidet je Feld",
        "apply_profile_changes": "Core F01 · neue, versionierte Profilversion",
        "plan_assessments": "Plan aus Intent und Vorbedingungen – deterministisch · Fan-out mit Send()",
        "assess_product": "Core F02 · Rule Engine (versionierte Entscheidungstabellen) · parallel je Produkt",
        "collect_assessments": "Ergebnisse der parallelen Prüfungen zusammenführen (Reducer)",
        "recommend": "Core F03 · nur SUITABLE · Fit-Score-Ranking ohne Provisionen",
        "explain": f"{_model('explanation')} · Grounded Generation nur aus Core-Fakten · Streaming",
        "check_explanation": "Core · Ausgabe-Guards G-01…G-05 · Wiederholung mit Feedback, dann Vorlage",
        "confirm_selection": "LangGraph interrupt() · Berater wählt Produkte und Beträge",
        "recheck_and_confirm": "Core F02 · Nachprüfung je Betrag und Portfolio-Regel R-03P",
        "research_assessment": "Core Retrieval · Hybrid Search (Volltext + lexikalisch, Vektor optional) · RRF",
        "run_assessment": "Core F02 · Rule Engine",
        "explain_assessment": f"{_model('assessment_explanation')} · ordnet nur geprüfte Regelaussagen",
        "confirm_assessment": "LangGraph interrupt() · Berater gibt die Prüfung frei",
        "qa_agent": (f"Tool-Loop über MCP (advisory-core) · {_model('qa')} · Lese-Tools: Prüfergebnis, Empfehlung, "
                     "Profil, Regeln, Regelwerk- und Produktsuche · Zitatprüfung"),
        "respond": "Antwort an den Berater · Audit-Ereignis in der Hash-Kette",
    }


def graph_view(graph: Any) -> dict[str, Any]:
    drawable = graph.get_graph()
    details = tech()
    nodes = []
    for node_id in drawable.nodes:
        label, component = NODE_META.get(node_id, (SHORT.get(node_id, node_id), "agent"))
        nodes.append({"id": node_id, "short": SHORT.get(node_id, node_id), "label": label,
                      "kind": "flow" if node_id in (START, END) else _KIND_BY_COMPONENT.get(component, "flow"),
                      "tech": details.get(node_id, ""), "pos": POSITIONS.get(node_id)})
    edges = [{"source": e.source, "target": e.target, "conditional": bool(e.conditional)} for e in drawable.edges]
    return {"nodes": nodes, "edges": edges, "lanes": LANES, "kinds": KINDS}
