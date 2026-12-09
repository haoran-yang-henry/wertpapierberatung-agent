"""Q&A-Sub-Agent: eigener kleiner Tool-Loop über die lesenden MCP-Tools des Servers „advisory-core“.

- Tools kommen per MCP (``tools/list``) vom Server; die Sitzung setzt der Agent in ``_meta``, nie das Modell.
- Der Loop begrenzt Modell- und Tool-Aufrufe und schwärzt IBANs in Tool-Ergebnissen und Antwort.
- Ausgabe-Guard: jede genannte Regel-ID/Fundstelle muss in den Tool-Ergebnissen dieses Laufs vorkommen.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import re
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.runnables import RunnableLambda

from advisory_agent import tracing
from advisory_agent.graph.conversation import conversation_prompt
from advisory_agent.graph.events import emit, step
from advisory_agent.graph.state import AdvisoryState
from advisory_agent.guards import IBAN
from advisory_agent.i18n import lang_of, tr
from advisory_agent.llm import LLMGateway, task_prompt
from advisory_agent.mcp_tools import McpSession, root_cause

log = logging.getLogger(__name__)
NO_BASIS = "Dazu liegt keine belastbare Information vor."
NO_BASIS_EN = "No reliable information is available on this."
MAX_QA_ATTEMPTS = 2  # Guard-Treffer → ein Reparaturversuch mit Feedback, danach deterministische Vorlage
MAX_MODEL_CALLS = MAX_TOOL_CALLS = 6  # je Versuch
_IBAN = re.compile(IBAN)
_STATUS_DE = {"SUITABLE": "geeignet", "NOT_SUITABLE": "nicht geeignet", "REVIEW_REQUIRED": "manuell zu prüfen"}
_STATUS_EN = {"SUITABLE": "suitable", "NOT_SUITABLE": "not suitable", "REVIEW_REQUIRED": "subject to manual review"}
_LOCATOR = re.compile(r"Art\.\s*\d+[a-z]?(?:\s*Abs\.\s*\d+)?(?:\s*lit\.\s*[a-z]\b)?|§\s*\d+[a-z]?(?:\s*Abs\.\s*\d+)?|Kap\.\s*\d+(?:\.\d+)?")


def no_basis(lang: str | None) -> str:
    return tr(lang, NO_BASIS, NO_BASIS_EN)


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip().lower()


def citation_guard(answer: str, evidence: str) -> list[str]:
    """Leere Liste = bestanden. Sonst: Liste der Probleme (fehlende Belege, keine Quelle)."""
    rule_ids = sorted(set(re.findall(r"\bR-\d{2}P?\b", answer)))
    locators = sorted({_norm(m) for m in _LOCATOR.findall(answer)})
    problems = [f"{r} nicht in den Tool-Ergebnissen" for r in rule_ids if r not in evidence]
    problems += [f"Fundstelle „{loc}“ nicht in den Tool-Ergebnissen" for loc in locators if loc not in _norm(evidence)]
    if not rule_ids and not locators and NO_BASIS not in answer and NO_BASIS_EN not in answer:
        problems.append("Antwort ohne Regel-ID oder Fundstelle")
    return problems


def repair_note(problems: list[str], lang: str = "de") -> str:
    """Rückmeldung des Citation-Guards an den Sub-Agenten (zweiter Versuch im selben Turn, mit seinen Tool-Ergebnissen)."""
    return ("Prüfhinweis des Ausgabe-Guards (keine Nachricht des Beraters): " + "; ".join(problems) + ". "
            "Belege jede Regel-ID und Fundstelle mit einem Tool-Ergebnis aus diesem Turn – Regel-IDs liefern get_rules, "
            "get_assessment und get_recommendation, Fundstellen search_regulations – oder lass die Aussage weg. "
            "Nenne nicht belegte IDs oder Fundstellen überhaupt nicht, auch nicht, um ihr Weglassen zu erklären, "
            "und erwähne diesen Prüfhinweis nicht. Gib danach die vollständige Antwort erneut aus. "
            f"Ohne Grundlage antworte: „{no_basis(lang)}“")


def assessment_for(state: AdvisoryState, product_id: str) -> dict[str, Any] | None:
    standalone = (state.get("standalone_assessment") or {}).get("assessment") or {}
    version = (state.get("profile") or {}).get("version")
    if standalone.get("product_id") == product_id and standalone.get("profile_version") == version:
        return standalone
    return (state.get("assessments") or {}).get(product_id)


def redact(text: str) -> str:
    return _IBAN.sub("[IBAN]", text)


def own_context(coro: Any) -> asyncio.Task[Any]:
    """LangChain-Run in eigenem Kontext ausführen. LangChain meldet Run-Enden aus einer eigenen Task (``@shielded``), dort
    kann der Langfuse-Handler den OTel-Kontext nicht zurücksetzen: Der Span bliebe beim Aufrufer „aktuell“ und spätere
    Tool- oder Guardrail-Observations hingen unter ihm statt unter ihrem Elternteil."""
    return asyncio.create_task(coro, context=contextvars.copy_context())


async def tool_loop(bound: Any, tools: McpSession, messages: list[BaseMessage],
                    evidence: list[str], lang: str = "de") -> tuple[str, list[BaseMessage]]:
    """ReAct-Schleife ohne Agent-Framework: Modell → MCP-Tools → Modell, bis keine Tool-Aufrufe mehr kommen.
    ``bound``: Modell mit gebundenen MCP-Tool-Schemas."""
    calls, start = 0, len(messages)
    for _ in range(MAX_MODEL_CALLS):
        reply = await own_context(bound.ainvoke(messages))  # Tool-Spans sonst unter der letzten Generation
        messages = [*messages, reply]
        if not reply.tool_calls:
            break
        for call in reply.tool_calls:
            if calls >= MAX_TOOL_CALLS:
                content = json.dumps({"error": "Tool-Limit erreicht – antworte mit den vorliegenden Ergebnissen."},
                                     ensure_ascii=False)
            else:
                calls += 1
                with tracing.tool(call["name"], input=call["args"]) as obs:
                    content, failed = await tools.call(call["name"], call["args"])
                    content = redact(content)
                    obs.update(output=content[:4000], **({"level": "WARNING"} if failed else {}))
                evidence.append(content)
                emit("tool", {"tool": call["name"], "preview": content[:160]})
            messages.append(ToolMessage(content=content, tool_call_id=call["id"], name=call["name"]))
    answer = next((m.text for m in reversed(messages[start:]) if isinstance(m, AIMessage) and m.text), no_basis(lang))
    return redact(answer), messages


def _clip(text: str, limit: int) -> str:
    """Auf Wortgrenze kürzen – ein abgeschnittenes Wort liest sich in der Demo wie ein Fehler."""
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0].rstrip(",;:") + " …"


async def template_answer(state: AdvisoryState, core: Any, question: str, *,
                          blocked: bool = False) -> tuple[str, list[str]]:
    """Deterministische Antwort aus Prüfergebnissen und Regelwerk (Offline-Modus, Guard- und MCP-Fallback).
    Rahmen in der Sprache des Turns; Kriterien, Details und Fundstellen zitiert sie deutsch aus dem Core."""
    lang = lang_of(state)
    lines: list[str] = []
    criteria_terms: list[str] = []
    for pid in (state.get("router") or {}).get("product_ids") or []:
        a = assessment_for(state, pid)
        if not a:
            continue
        full = await core.assessment(a["id"])
        open_rules = [c for c in full["criteria"] if c["outcome"] != "PASS"]
        criteria_terms += [c["criterion"] for c in open_rules]
        name, count, version = full["product_name"], len(full["criteria"]), full["profile_version"]
        if not open_rules:
            lines.append(tr(lang, f"{name} ist geeignet: alle {count} Kriterien erfüllt (Profil v{version}).",
                            f"{name} is suitable: all {count} criteria met (profile v{version})."))
        else:
            status = tr(lang, _STATUS_DE[full["status"]], _STATUS_EN[full["status"]])
            lines.append(tr(lang, f"{name} ist {status}: ", f"{name} is {status}: ") + "; ".join(
                f"{c['rule_id']} {c['criterion']} – {c['detail']} ({c['reference']})" for c in open_rules) + ".")
    hits = await core.search_regulations(" ".join(criteria_terms) or question, 2)
    if blocked and not lines:
        lines.append(tr(lang, "Eine belegte Antwort war nicht möglich.", "An evidenced answer was not possible.")
                     + (tr(lang, " Passende Fundstellen:", " Relevant references:") if hits else ""))
    elif hits and not lines:
        lines.append(tr(lang, "Fundstellen zur Frage:", "References for the question:"))
    elif hits:
        lines.append(tr(lang, "Fundstellen:", "References:"))
    lines += [f"- {h['source']} {h['locator']} ({h['title']}): {_clip(h['text'], 180)}" if h.get("title")
              else f"- {h['source']} {h['locator']}: {_clip(h['text'], 180)}" for h in hits]
    text = "\n".join(lines) if lines else no_basis(lang)
    return text, [text]


async def _answer_with_tools(state: AdvisoryState, ctx: Any, llm: LLMGateway, tools: McpSession,
                             question: str) -> tuple[str, list[str], str]:
    """Bis zu MAX_QA_ATTEMPTS Versuche; der Zitat-Guard prüft gegen die Tool-Ergebnisse, sonst Vorlage."""
    evidence: list[str] = []
    lang = lang_of(state)
    system = (task_prompt("qa") + f"\n\nSitzungskontext: Profil v{(state.get('profile') or {}).get('version')}, "
              f"Profilstatus {state.get('profile_status')}, Antwortsprache {tr(lang, 'Deutsch', 'Englisch')}.")
    messages: list[BaseMessage] = [SystemMessage(system), HumanMessage(conversation_prompt(state, question))]
    model = LLMGateway.meta("qa")["model"]
    bound = llm.chat("qa").bind_tools(tools.schemas())  # ein Modell je Turn, auch für den Reparaturversuch

    async def run_attempt(_: dict[str, Any]) -> dict[str, Any]:
        nonlocal messages
        answer, messages = await tool_loop(bound, tools, messages, evidence, lang)
        return {"answer": answer, "tool_results": len(evidence)}

    # Eigener LangChain-Run je Versuch: Langfuse zeigt ihn als Agent ("agent" im Namen), Generationen und Tool-Spans
    # hängen darunter. Eigener Name, sonst hinge im Trace "qa_agent" (Knoten) unter "qa_agent".
    subagent = RunnableLambda(run_attempt, name="qa-subagent")
    for attempt in range(1, MAX_QA_ATTEMPTS + 1):
        answer = (await own_context(subagent.ainvoke({"attempt": attempt, "tools": [t.name for t in tools.tools]})))["answer"]
        action = "retry" if attempt < MAX_QA_ATTEMPTS else "template"
        with tracing.guardrail("check-citations",
                               input={"attempt": attempt, "answer": answer, "tool_results": len(evidence)}) as g:
            problems = citation_guard(answer, "\n".join(evidence))
            blocked = bool(problems) and answer != no_basis(lang)
            then = "neuer Versuch" if action == "retry" else "Vorlage"
            g.update(output={"passed": not blocked, "problems": problems},
                     **(tracing.flagged(f"{len(problems)} Belegprobleme → {then}") if blocked else {}))
        if not blocked:
            return answer, evidence, model
        emit("guard", {"attempt": attempt, "violations": [{"guard": "QA-CITATION", "message": p} for p in problems],
                       "action": action})
        try:
            await ctx.core.agent_event("GUARD_BLOCKED", state.get("session_id"),
                                       {"guard": "QA-CITATION", "attempt": attempt, "problems": problems})
        except Exception:  # noqa: BLE001
            pass
        if action == "retry":
            messages = [*messages, HumanMessage(repair_note(problems, lang))]
    answer, evidence = await template_answer(state, ctx.core, question, blocked=True)
    return answer, evidence, "template (Guard)"


@step("qa_agent")
async def qa_agent(state: AdvisoryState, runtime: Any) -> dict[str, Any]:
    ctx = runtime.context
    llm: LLMGateway = ctx.llm
    question = next((m.text for m in reversed(state.get("messages") or []) if isinstance(m, HumanMessage)), "")
    lang = lang_of(state)
    if (state.get("router") or {}).get("needs_product"):
        return {"answer": tr(lang, "Welches Produkt meinen Sie? Bitte nennen Sie den Produktnamen.",
                             "Which product do you mean? Please name the product."),
                "__summary__": tr(lang, "Produktname für die Rückfrage erforderlich", "Product name required")}
    evidence: list[str] = []
    model = "fallback"
    if llm.online and ctx.mcp is not None:
        try:
            async with ctx.mcp.session(state["session_id"]) as tools:
                answer, evidence, model = await _answer_with_tools(state, ctx, llm, tools, question)
        except Exception as e:  # noqa: BLE001 – Degradation: MCP-Server oder Modell nicht erreichbar → Vorlage
            cause = root_cause(e)
            log.warning("Q&A über MCP fehlgeschlagen: %s: %s", type(cause).__name__, cause)
            answer, evidence = await template_answer(state, ctx.core, question)
            model = f"fallback ({type(cause).__name__})"
    else:
        answer, evidence = await template_answer(state, ctx.core, question)
    try:
        await ctx.core.agent_event("QUESTION_ANSWERED", state.get("session_id"),
                                   {"model": model, "rule_ids": sorted(set(re.findall(r"\bR-\d{2}P?\b", answer))),
                                    "tool_results": len(evidence)})
    except Exception:  # noqa: BLE001
        pass
    return {"answer": answer, "__summary__": tr(lang, f"{model} · {len(evidence)} Tool-Ergebnisse",
                                                 f"{model} · {len(evidence)} tool results")}
