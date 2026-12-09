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
from advisory_agent.i18n import tr
from advisory_agent.llm import TASKS
from advisory_agent.mcp_tools import root_cause

API_VERSION = 3  # Oberfläche prüft beim Start, ob der laufende Agent-Dienst zu ihren Dateien passt (3: Accept-Language)
log = logging.getLogger(__name__)

TOOL_SOURCES = {
    "get_assessment": "Core-API · Prüfergebnis dieser Sitzung zum aktuellen Profil",
    "get_recommendation": "Core-API · Empfehlung dieser Sitzung zum aktuellen Profil",
    "get_profile_summary": "Core-API · pseudonymisiertes Profil mit Validierung",
    "get_rules": "Core-API · gültiges Regelwerk (Regel-IDs, Fundstellen)",
    "search_regulations": "Core-API · Retrieval im Regelwerk",
    "search_products": "Core-API · Retrieval in Produktdokumenten",
}
TOOL_SOURCES_EN = {
    "get_assessment": "Core API · assessment of this session for the current profile",
    "get_recommendation": "Core API · recommendation of this session for the current profile",
    "get_profile_summary": "Core API · pseudonymised profile with validation",
    "get_rules": "Core API · applicable rulebook (rule IDs, references)",
    "search_regulations": "Core API · retrieval in the regulations",
    "search_products": "Core API · retrieval in product documents",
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
SKILLS_EN = {
    "router": ("Detect intent", "RouterDecision (Structured Output)",
               "confidence below 0.6 → no domain flow; offline keyword routing"),
    "extraction": ("Analyse conversation note (F01)", "profile fields with verbatim evidence (Structured Output)",
                   "Core matches against the profile, advisor decides per field"),
    "explanation": ("Explain recommendation (F03)", "one paragraph per candidate",
                    "explanation guard checks figures and products, 1 retry, else template"),
    "assessment_explanation": ("Explain assessment (F02)", "order of the rule IDs (Structured Output)",
                               "sentences come from the rule results, the LLM only orders them"),
    "qa": ("Answer questions", "answer with rule ID or reference (tool loop over MCP, read tools only)",
           "citation guard against the tool results, 1 repair attempt with feedback, else template"),
}

TASK_SHORT = {"router": "Routing", "extraction": "Extraktion", "explanation": "Begründung",
              "assessment_explanation": "Prüfungserläuterung", "qa": "Rückfragen"}
TASK_SHORT_EN = {"router": "routing", "extraction": "extraction", "explanation": "rationale",
                 "assessment_explanation": "assessment explanation", "qa": "questions"}

DATA_FLOW = [
    "Kunden-, Produkt- und Zielmarktdaten kommen nur über Adapter im Core: validiert, versioniert, mit Quelle.",
    "Die Regeln entscheiden auf diesem Stand. Prüfsumme des Regelwerks und Input-Hash stehen im Audit.",
    "Die KI liest nur über den MCP-Server „advisory-core“: Lese-Tools, an die Sitzung gebunden, ohne Schreibrechte.",
    "Externe MCP-Quellen (etwa Marktdaten) nur für Rückfragen und als extern gekennzeichnet, nie für die Eignung.",
]
DATA_FLOW_EN = [
    "Client, product and target-market data enter only through adapters in the Core: validated, versioned, with source.",
    "The rules decide on this data. The rulebook checksum and the input hash are recorded in the audit trail.",
    "The AI reads only through the MCP server “advisory-core”: read tools bound to the session, no write access.",
    "External MCP sources (such as market data) only for questions and marked as external, never for suitability.",
]


async def tool_catalog(ctx: AgentContext, lang: str = "de") -> list[dict[str, Any]]:
    """``tools/list`` des MCP-Servers; ``source`` zeigt, woher das Tool seine Daten liest."""
    if ctx.mcp is None:
        raise RuntimeError("kein MCP-Server konfiguriert")
    sources = TOOL_SOURCES_EN if lang == "en" else TOOL_SOURCES
    return [{**t, "source": sources.get(t["name"], "–")} for t in await ctx.mcp.catalog()]


def skill_catalog(lang: str = "de") -> list[dict[str, Any]]:
    texts = SKILLS_EN if lang == "en" else SKILLS
    return [{"task": task, "name": spec.name, "prompt": spec.prompt, "model": spec.model, "effort": spec.effort,
             "purpose": texts[task][0], "output": texts[task][1], "guard": texts[task][2]}
            for task, spec in TASKS.items()]


async def _optional(call: Any) -> dict[str, Any] | None:
    try:
        return await call
    except Exception as exc:  # noqa: BLE001 – Ansicht bleibt nutzbar, Status zeigt den Ausfall
        log.warning("Systemansicht ohne Daten aus Core bzw. MCP-Server: %s", type(root_cause(exc)).__name__)
        return None


def _item(name: str, status: str, detail: str) -> dict[str, str]:
    return {"name": name, "status": status, "detail": detail}


async def system_view(settings: AgentSettings, ctx: AgentContext, graph: Any, lang: str = "de") -> dict[str, Any]:
    def t(de: str, en: str) -> str:
        return tr(lang, de, en)

    info, chain, listed = await asyncio.gather(_optional(ctx.core.system_info()), _optional(ctx.core.audit_verify()),
                                               _optional(tool_catalog(ctx, lang)))
    tools = listed or []
    registry = load_registry()
    task_short = TASK_SHORT_EN if lang == "en" else TASK_SHORT
    by_model: dict[str, list[str]] = {}
    for task, spec in TASKS.items():
        by_model.setdefault(spec.model, []).append(task_short.get(task, task))
    llm_detail = " · ".join(f"{model} ({', '.join(tasks)})" for model, tasks in by_model.items())
    nodes = len([n for n in graph.get_graph().nodes if not n.startswith("__")])
    checkpointer = type(graph.checkpointer).__name__
    retrieval = (info or {}).get("retrieval") or {}
    methods = " + ".join(retrieval.get("methods") or ["–"]) + (f" · {retrieval['fusion']}" if retrieval.get("fusion") else "")
    ruleset = (info or {}).get("ruleset")
    core_down = info is None

    # Quellen und Modi der Datenschicht kommen aus dem Core (deutsch, Core bleibt einsprachig)
    data_items = [_item(s["name"], s["mode"], s["detail"]) for s in (info or {}).get("sources", [])]
    if core_down:
        data_items = [_item("Advisory Core", "off", t("nicht erreichbar", "unreachable"))]
    mcp_target = ctx.mcp.target if ctx.mcp else "–"
    capability = (t(f"MCP advisory-core nicht erreichbar ({mcp_target})", f"MCP advisory-core unreachable ({mcp_target})")
                  if listed is None else t(f"MCP advisory-core · {len(tools)} Lese-Tools", f"MCP advisory-core · {len(tools)} read tools"))
    capability += t(f" · Skills: {len(TASKS)} eingebaut, {len(skill_folders())} vorbereitet · Plugins: {len(registry.plugins)} geplant",
                    f" · Skills: {len(TASKS)} built in, {len(skill_folders())} prepared · Plugins: {len(registry.plugins)} planned")
    valid = bool(chain and chain.get("valid"))
    layers = [
        {"id": "application", "title": "Application Layer", "subtitle": t("Interaktion und Freigabe", "interaction and approval"), "items": [
            _item(t("Berater-Cockpit", "Advisor cockpit"), "active",
                  t("FastAPI · SSE-Streaming · Sitzungsverlauf", "FastAPI · SSE streaming · session history")),
            _item("Human Review", "active", t("LangGraph interrupt(): Profiländerungen, Produktauswahl, Prüfergebnis",
                                              "LangGraph interrupt(): profile changes, product selection, assessment")),
            _item(t("Kundenkanal", "Client channel"), "planned", t("perspektivisch", "later")),
        ]},
        {"id": "ai", "title": "AI Layer", "subtitle": t("orchestriert und formuliert, entscheidet nicht",
                                                        "orchestrates and phrases, does not decide"), "items": [
            _item("Agent Orchestrator", "active",
                  t(f"LangGraph · {nodes} Knoten · {checkpointer} · Fachschritte über die Core-API, nach Freigabe",
                    f"LangGraph · {nodes} nodes · {checkpointer} · domain steps via the Core API, after approval")),
            _item("LLM Service", "active" if ctx.llm.online else "off",
                  llm_detail if ctx.llm.online else t("offline: Vorlagen und Schlüsselwort-Routing",
                                                      "offline: templates and keyword routing")),
            _item("Capability Interface", "off" if listed is None else "active", capability),
        ]},
        {"id": "backend", "title": "Backend Layer", "subtitle": t("deterministische Fachlogik", "deterministic domain logic"), "items": [
            _item("Client Profile Service", "off" if core_down else "active",
                  t("Profilversionen, Validierung V-01 bis V-04", "profile versions, validation V-01 to V-04")),
            _item("Suitability Service", "off" if core_down else "active",
                  t(f"Regelwerk {ruleset['id']} {ruleset['version']} · Prüfsumme {ruleset['checksum'][:10]}…",
                    f"Rulebook {ruleset['id']} {ruleset['version']} · checksum {ruleset['checksum'][:10]}…")
                  if ruleset else t("Regelwerk nicht abrufbar", "rulebook not available")),
            _item("Recommendation Service", "off" if core_down else "active",
                  t("nur geeignete Produkte, Fit-Score", "suitable products only, fit score")),
            _item("Retrieval Service", "off" if core_down else "active", methods),
        ]},
        {"id": "data", "title": "Data & Integration Layer", "subtitle": t("führende Daten und abgeleiteter Suchindex",
                                                                         "master data and derived search index"), "items": [
            *data_items,
            _item(t("Kernbank · DMS", "Core banking · DMS"), "planned",
                  t("Enterprise-APIs über Core-Adapter", "enterprise APIs via Core adapters")),
            _item(t("Relationale Datenbank", "Relational database"), "off" if core_down else "active",
                  "PostgreSQL" if (info or {}).get("storage") == "postgres" else t("In-Memory (Test und Offline)",
                                                                                   "in-memory (test and offline)")),
            _item(t("Vektorindex", "Vector index"), "active" if retrieval.get("vector") else "off",
                  "BGE-M3 · pgvector" if retrieval.get("vector") else t("nicht konfiguriert (EMBEDDINGS_URL)",
                                                                        "not configured (EMBEDDINGS_URL)")),
        ]},
        {"id": "governance", "title": "Security & Governance", "subtitle": t("schichtübergreifend", "cross-layer"), "items": [
            _item("IAM", "planned", t(f"Pilot: SSO und Rollen · Prototyp mit Berater-ID {settings.advisor_id}",
                                      f"pilot: SSO and roles · prototype with advisor ID {settings.advisor_id}")),
            _item(t("Datenschutz", "Data protection"), "active",
                  t("IBAN und E-Mail geschwärzt, Profil pseudonymisiert, Notizen im Verlauf nur als Vorschau",
                    "IBAN and email redacted, profile pseudonymised, notes kept only as a preview in the history")),
            _item("Audit Trail", "off" if chain is None else "active" if valid else "warn",
                  t("nicht abrufbar", "not available") if chain is None else
                  t(f"Hash-Kette {'gültig' if valid else 'unterbrochen'} · {chain.get('count', 0)} Ereignisse",
                    f"hash chain {'valid' if valid else 'broken'} · {chain.get('count', 0)} events")),
            _item("Monitoring", "active" if settings.langfuse_enabled else "off",
                  t("Langfuse-Trace je Lauf", "Langfuse trace per run") if settings.langfuse_enabled
                  else t("Langfuse nicht konfiguriert", "Langfuse not configured")),
        ]},
    ]
    return {"api": API_VERSION, "layers": layers, "tools": tools, "skills": skill_catalog(lang),
            "data_flow": DATA_FLOW_EN if lang == "en" else DATA_FLOW}
