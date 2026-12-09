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

from advisory_agent.graph.events import NODE_META, node_label
from advisory_agent.i18n import tr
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
KINDS_EN = {
    "llm": "AI · LLM",
    "agent": "AI agent · tools",
    "rule": "Domain logic · Core",
    "retrieval": "Research · RAG",
    "hitl": "Advisor · HITL",
    "flow": "Orchestration",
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
SHORT_EN = {
    START: "Start", END: "End",
    "ingest_message": "Check input", "route_intent": "Detect intent", "load_context": "Load profile",
    "out_of_scope": "Clarify", "profile_blocked": "Profile blocked",
    "extract_profile": "Analyse note", "confirm_profile": "Changes", "apply_profile_changes": "Profile v+1",
    "plan_assessments": "Check plan", "assess_product": "Rules / product", "collect_assessments": "Results",
    "recommend": "Ranking", "explain": "Rationale", "check_explanation": "Guards G-01…05",
    "confirm_selection": "Selection", "recheck_and_confirm": "Re-check",
    "research_assessment": "Find sources", "run_assessment": "Check rules", "explain_assessment": "Explain",
    "confirm_assessment": "Approval", "qa_agent": "Research agent", "respond": "Answer + audit",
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
LANE_TEXT_EN = [
    ("F01 Client analysis", "Note → profile proposal → advisor → profile version"),
    ("Questions", "Research agent with tools on Core data"),
    ("F02 → F03 Advice", "Check → ranking → rationale → selection"),
    ("F02 Single check", "Research → rules → explanation → approval"),
]


def _model(task: str) -> str:
    spec = TASKS[task]
    family, *version = spec.model.removeprefix("claude-").split("-")
    return f"Claude {family.capitalize()} {'.'.join(version)} · Prompt {spec.prompt}"


def tech(lang: str = "de") -> dict[str, str]:
    def t(de: str, en: str) -> str:
        return tr(lang, de, en)

    return {
        "ingest_message": t("Eingabe-Guards: Länge, PII-Schwärzung, Injection-Heuristik – deterministisch",
                            "Input guards: length, PII redaction, injection heuristic – deterministic"),
        "route_intent": f"{_model('router')} · Structured Output · "
                        + t("Fallback: Schlüsselwort-Regeln", "fallback: keyword rules"),
        "load_context": t("Core F01 · Profil laden, Validierung V-01…V-04 (Schema und Regeln)",
                          "Core F01 · load profile, validation V-01…V-04 (schema and rules)"),
        "profile_blocked": t("Core F01 · unvollständiges Profil blockiert die Beratung",
                             "Core F01 · an incomplete profile blocks the advice"),
        "out_of_scope": t("Rückfrage oder Begrüßung – regelbasiert, ohne LLM",
                          "Clarifying question or greeting – rule-based, no LLM"),
        "extract_profile": f"{_model('extraction')} · "
                           + t("Structured Output mit Beleg je Feld", "Structured Output with evidence per field"),
        "confirm_profile": "LangGraph interrupt() · Checkpoint · "
                           + t("Berater entscheidet je Feld", "advisor decides per field"),
        "apply_profile_changes": t("Core F01 · neue, versionierte Profilversion", "Core F01 · new, versioned profile version"),
        "plan_assessments": t("Plan aus Intent und Vorbedingungen – deterministisch · Fan-out mit Send()",
                              "Plan from intent and preconditions – deterministic · fan-out with Send()"),
        "assess_product": t("Core F02 · Rule Engine (versionierte Entscheidungstabellen) · parallel je Produkt",
                            "Core F02 · rule engine (versioned decision tables) · parallel per product"),
        "collect_assessments": t("Ergebnisse der parallelen Prüfungen zusammenführen (Reducer)",
                                 "Merge the results of the parallel assessments (reducer)"),
        "recommend": t("Core F03 · nur SUITABLE · Fit-Score-Ranking ohne Provisionen",
                       "Core F03 · SUITABLE only · fit-score ranking without commissions"),
        "explain": f"{_model('explanation')} · " + t("Grounded Generation nur aus Core-Fakten · Streaming",
                                                     "grounded generation from Core facts only · streaming"),
        "check_explanation": t("Core · Ausgabe-Guards G-01…G-05 · Wiederholung mit Feedback, dann Vorlage",
                               "Core · output guards G-01…G-05 · retry with feedback, then template"),
        "confirm_selection": "LangGraph interrupt() · " + t("Berater wählt Produkte und Beträge",
                                                            "advisor chooses products and amounts"),
        "recheck_and_confirm": t("Core F02 · Nachprüfung je Betrag und Portfolio-Regel R-03P",
                                 "Core F02 · re-check per amount and portfolio rule R-03P"),
        "research_assessment": t("Core Retrieval · Hybrid Search (Volltext + lexikalisch, Vektor optional) · RRF",
                                 "Core retrieval · hybrid search (full text + lexical, vector optional) · RRF"),
        "run_assessment": t("Core F02 · Rule Engine", "Core F02 · rule engine"),
        "explain_assessment": f"{_model('assessment_explanation')} · "
                              + t("ordnet nur geprüfte Regelaussagen", "only orders checked rule statements"),
        "confirm_assessment": "LangGraph interrupt() · " + t("Berater gibt die Prüfung frei", "advisor approves the assessment"),
        "qa_agent": t(f"Tool-Loop über MCP (advisory-core) · {_model('qa')} · Lese-Tools: Prüfergebnis, Empfehlung, "
                      "Profil, Regeln, Regelwerk- und Produktsuche · Zitatprüfung",
                      f"Tool loop over MCP (advisory-core) · {_model('qa')} · read tools: assessment, recommendation, "
                      "profile, rules, regulation and product search · citation check"),
        "respond": t("Antwort an den Berater · Audit-Ereignis in der Hash-Kette",
                     "Answer to the advisor · audit event in the hash chain"),
    }


def graph_view(graph: Any, lang: str = "de") -> dict[str, Any]:
    drawable = graph.get_graph()
    details = tech(lang)
    short = SHORT_EN if lang == "en" else SHORT
    nodes = []
    for node_id in drawable.nodes:
        component = NODE_META[node_id][1] if node_id in NODE_META else "agent"
        label = node_label(node_id, lang) if node_id in NODE_META else short.get(node_id, node_id)
        nodes.append({"id": node_id, "short": short.get(node_id, node_id), "label": label,
                      "kind": "flow" if node_id in (START, END) else _KIND_BY_COMPONENT.get(component, "flow"),
                      "tech": details.get(node_id, ""), "pos": POSITIONS.get(node_id)})
    edges = [{"source": e.source, "target": e.target, "conditional": bool(e.conditional)} for e in drawable.edges]
    lanes = LANES if lang != "en" else [{**lane, "title": title, "subtitle": subtitle}
                                        for lane, (title, subtitle) in zip(LANES, LANE_TEXT_EN, strict=True)]
    return {"nodes": nodes, "edges": edges, "lanes": lanes, "kinds": KINDS_EN if lang == "en" else KINDS}
