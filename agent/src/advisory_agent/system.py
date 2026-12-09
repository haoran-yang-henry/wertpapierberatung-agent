"""Architekturansicht des Cockpits (PPT-Folie 7) mit Live-Status.

Zeigt je Schicht, welche Technik der Prototyp nutzt und ob sie aktiv ist, mit Demo-Daten läuft, vorbereitet oder
geplant ist. Der Status kommt aus Konfiguration und Core – nichts wird als aktiv gezeigt, was nicht läuft.

Die Tool-Liste ist die Live-Antwort des MCP-Servers „advisory-core“ auf ``tools/list``: genau die Lese-Tools, die der
Q&A-Agent nutzt. Schreibende Schritte laufen deterministisch über die Core-REST-API, nie über ein Modell.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from advisory_agent.config import AgentSettings
from advisory_agent.graph.state import AgentContext
from advisory_agent.extensions import load_registry, skill_folders
from advisory_agent.llm import TASKS
from advisory_agent.mcp_tools import root_cause

API_VERSION = 2  # Oberfläche prüft beim Start, ob der laufende Agent-Dienst zu ihren Dateien passt
log = logging.getLogger(__name__)

TOOL_SOURCES = {
    "get_assessment": "Core-API · Prüfergebnis dieser Sitzung zum aktuellen Profil",
    "get_recommendation": "Core-API · Empfehlung dieser Sitzung zum aktuellen Profil",
    "get_profile_summary": "Core-API · pseudonymisiertes Profil mit Validierung",
    "get_rules": "Core-API · gültiges Regelwerk (Regel-IDs, Fundstellen)",
    "search_regulations": "Core-API · Retrieval im Regelwerk",
    "search_products": "Core-API · Retrieval in Produktdokumenten",
}

# LLM-Aufgaben als versionierte Pakete: Prompt-Version, Modell, Ausgabeformat und Absicherung gehören zusammen.
SKILLS = {
    "router": ("Anliegen erkennen", "RouterDecision (Structured Output)",
               "Konfidenz unter 0,6 → kein Fachablauf; offline Schlüsselwort-Routing"),
    "extraction": ("Gesprächsnotiz auswerten (F01)", "Profilfelder mit wörtlichem Beleg (Structured Output)",
                   "Core gleicht mit dem Profil ab, Berater entscheidet je Feld"),
    "explanation": ("Empfehlung begründen (F03)", "Absatz je Kandidat",
                    "Erklärungs-Guard prüft Zahlen und Produkte, 1 Wiederholung, sonst Vorlage"),
    "assessment_explanation": ("Prüfergebnis erläutern (F02)", "Reihenfolge der Regel-IDs (Structured Output)",
                               "Sätze kommen aus den Regelergebnissen, das LLM ordnet nur"),
    "qa": ("Rückfragen beantworten", "Antwort mit Regel-ID oder Fundstelle (Tool-Loop über MCP, nur Lese-Tools)",
           "Zitat-Guard gegen die Tool-Ergebnisse, 1 Reparaturversuch mit Feedback, sonst Vorlage"),
}

TASK_SHORT = {"router": "Routing", "extraction": "Extraktion", "explanation": "Begründung",
              "assessment_explanation": "Prüfungserläuterung", "qa": "Rückfragen"}

DATA_FLOW = [
    "Kunden-, Produkt- und Zielmarktdaten kommen nur über Adapter im Core: validiert, versioniert, mit Quelle.",
    "Die Regeln entscheiden auf diesem Stand. Prüfsumme des Regelwerks und Input-Hash stehen im Audit.",
    "Die KI liest nur über den MCP-Server „advisory-core“: Lese-Tools, an die Sitzung gebunden, ohne Schreibrechte.",
    "Externe MCP-Quellen (etwa Marktdaten) nur für Rückfragen und als extern gekennzeichnet, nie für die Eignung.",
]


async def tool_catalog(ctx: AgentContext) -> list[dict[str, Any]]:
    """``tools/list`` des MCP-Servers; ``source`` zeigt, woher das Tool seine Daten liest."""
    if ctx.mcp is None:
        raise RuntimeError("kein MCP-Server konfiguriert")
    return [{**t, "source": TOOL_SOURCES.get(t["name"], "–")} for t in await ctx.mcp.catalog()]


def skill_catalog() -> list[dict[str, Any]]:
    return [{"task": task, "name": spec.name, "prompt": spec.prompt, "model": spec.model, "effort": spec.effort,
             "purpose": SKILLS[task][0], "output": SKILLS[task][1], "guard": SKILLS[task][2]}
            for task, spec in TASKS.items()]


async def _optional(call: Any) -> dict[str, Any] | None:
    try:
        return await call
    except Exception as exc:  # noqa: BLE001 – Ansicht bleibt nutzbar, Status zeigt den Ausfall
        log.warning("Systemansicht ohne Daten aus Core bzw. MCP-Server: %s", type(root_cause(exc)).__name__)
        return None


def _item(name: str, status: str, detail: str) -> dict[str, str]:
    return {"name": name, "status": status, "detail": detail}


async def system_view(settings: AgentSettings, ctx: AgentContext, graph: Any) -> dict[str, Any]:
    info, chain, listed = await asyncio.gather(_optional(ctx.core.system_info()), _optional(ctx.core.audit_verify()),
                                               _optional(tool_catalog(ctx)))
    tools = listed or []
    registry = load_registry()
    by_model: dict[str, list[str]] = {}
    for task, spec in TASKS.items():
        by_model.setdefault(spec.model, []).append(TASK_SHORT.get(task, task))
    llm_detail = " · ".join(f"{model} ({', '.join(tasks)})" for model, tasks in by_model.items())
    nodes = len([n for n in graph.get_graph().nodes if not n.startswith("__")])
    checkpointer = type(graph.checkpointer).__name__
    retrieval = (info or {}).get("retrieval") or {}
    methods = " + ".join(retrieval.get("methods") or ["–"]) + (f" · {retrieval['fusion']}" if retrieval.get("fusion") else "")
    ruleset = (info or {}).get("ruleset")
    core_down = info is None

    data_items = [_item(s["name"], s["mode"], s["detail"]) for s in (info or {}).get("sources", [])]
    if core_down:
        data_items = [_item("Advisory Core", "off", "nicht erreichbar")]
    layers = [
        {"id": "application", "title": "Application Layer", "subtitle": "Interaktion und Freigabe", "items": [
            _item("Berater-Cockpit", "active", "FastAPI · SSE-Streaming · Sitzungsverlauf"),
            _item("Human Review", "active", "LangGraph interrupt(): Profiländerungen, Produktauswahl, Prüfergebnis"),
            _item("Kundenkanal", "planned", "perspektivisch"),
        ]},
        {"id": "ai", "title": "AI Layer", "subtitle": "orchestriert und formuliert, entscheidet nicht", "items": [
            _item("Agent Orchestrator", "active",
                  f"LangGraph · {nodes} Knoten · {checkpointer} · Fachschritte über die Core-API, nach Freigabe"),
            _item("LLM Service", "active" if ctx.llm.online else "off",
                  llm_detail if ctx.llm.online else "offline: Vorlagen und Schlüsselwort-Routing"),
            _item("Capability Interface", "off" if listed is None else "active",
                  (f"MCP advisory-core nicht erreichbar ({ctx.mcp.target if ctx.mcp else '–'})" if listed is None else
                   f"MCP advisory-core · {len(tools)} Lese-Tools") +
                  f" · Skills: {len(TASKS)} eingebaut, {len(skill_folders())} vorbereitet · Plugins: {len(registry.plugins)} geplant"),
        ]},
        {"id": "backend", "title": "Backend Layer", "subtitle": "deterministische Fachlogik", "items": [
            _item("Client Profile Service", "off" if core_down else "active", "Profilversionen, Validierung V-01 bis V-04"),
            _item("Suitability Service", "off" if core_down else "active",
                  f"Regelwerk {ruleset['id']} {ruleset['version']} · Prüfsumme {ruleset['checksum'][:10]}…"
                  if ruleset else "Regelwerk nicht abrufbar"),
            _item("Recommendation Service", "off" if core_down else "active", "nur geeignete Produkte, Fit-Score"),
            _item("Retrieval Service", "off" if core_down else "active", methods),
        ]},
        {"id": "data", "title": "Data & Integration Layer", "subtitle": "führende Daten und abgeleiteter Suchindex", "items": [
            *data_items,
            _item("Kernbank · DMS", "planned", "Enterprise-APIs über Core-Adapter"),
            _item("Relationale Datenbank", "off" if core_down else "active",
                  "PostgreSQL" if (info or {}).get("storage") == "postgres" else "In-Memory (Test und Offline)"),
            _item("Vektorindex", "active" if retrieval.get("vector") else "off",
                  "BGE-M3 · pgvector" if retrieval.get("vector") else "nicht konfiguriert (EMBEDDINGS_URL)"),
        ]},
        {"id": "governance", "title": "Security & Governance", "subtitle": "schichtübergreifend", "items": [
            _item("IAM", "planned", f"Pilot: SSO und Rollen · Prototyp mit Berater-ID {settings.advisor_id}"),
            _item("Datenschutz", "active", "IBAN und E-Mail geschwärzt, Profil pseudonymisiert, Notizen im Verlauf nur als Vorschau"),
            _item("Audit Trail", "off" if chain is None else "active" if chain.get("valid") else "warn",
                  "nicht abrufbar" if chain is None else
                  f"Hash-Kette {'gültig' if chain.get('valid') else 'unterbrochen'} · {chain.get('count', 0)} Ereignisse"),
            _item("Monitoring", "active" if settings.langfuse_enabled else "off",
                  "Langfuse-Trace je Lauf" if settings.langfuse_enabled else "Langfuse nicht konfiguriert"),
        ]},
    ]
    return {"api": API_VERSION, "layers": layers, "tools": tools, "skills": skill_catalog(), "data_flow": DATA_FLOW}
