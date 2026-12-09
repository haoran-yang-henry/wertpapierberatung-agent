"""Langfuse-Trace-Struktur nach Best Practices – ohne Netz: In-Memory-Exporter statt Langfuse Cloud.

Geprüft wird, was Filter, Evaluatoren und Dashboards in Langfuse voraussetzen: ein Trace je Turn mit lesbarer
Ein-/Ausgabe an der Wurzel, Sitzung/Berater, stabile Namen, korrekte Typen und Verschachtelung, kein Framework-Rauschen.
"""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from langchain_core.messages import AIMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.util.instrumentation import InstrumentationScope

from advisory_agent import tracing
from advisory_agent.config import AgentSettings
from advisory_agent.graph.build import build_graph, routing_functions
from advisory_agent.main import make_runner
from conftest import collect, of, offline_settings
from test_graph_flows import S3, new_session, s2
from test_llm_paths import BAD, GOOD, FakeGateway, decision, prepare, runner_with

TYPE, LEVEL = "langfuse.observation.type", "langfuse.observation.level"


@pytest.fixture
def exporter():
    exp = InMemorySpanExporter()
    key = uuid.uuid4().hex[:8]  # Langfuse hält Ressourcen je Public Key – nach shutdown() nicht wiederverwendbar
    settings = AgentSettings(llm_offline=True, anthropic_api_key=None, langfuse_public_key=f"pk-lf-test-{key}",
                             langfuse_secret_key=f"sk-lf-test-{key}", langfuse_base_url="http://127.0.0.1:9")
    assert tracing.init(settings, hidden_spans=routing_functions(build_graph()), span_exporter=exp)
    yield exp
    tracing.shutdown()


def finished(exp: InMemorySpanExporter) -> list[ReadableSpan]:
    tracing.flush()
    spans = list(exp.get_finished_spans())
    exp.clear()
    return spans


def io(span: ReadableSpan, key: str) -> Any:
    raw = (span.attributes or {}).get(f"langfuse.observation.{key}")
    return json.loads(raw) if isinstance(raw, str) else raw


class Tree:
    def __init__(self, spans: list[ReadableSpan]) -> None:
        self.spans = spans
        self.by_id = {s.context.span_id: s for s in spans}

    def named(self, name: str) -> list[ReadableSpan]:
        return [s for s in self.spans if s.name == name]

    def parent(self, span: ReadableSpan) -> ReadableSpan | None:
        return self.by_id.get(span.parent.span_id) if span.parent else None

    def roots(self) -> list[ReadableSpan]:
        return [s for s in self.spans if self.parent(s) is None]


def assert_one_turn(tree: Tree, session_id: str) -> ReadableSpan:
    [root] = tree.roots()  # genau eine Wurzel: keine verwaisten Spans, keine SDK-Dubletten
    attrs = root.attributes or {}
    assert root.name == tracing.TRACE_NAME and attrs[TYPE] == "agent"
    assert attrs["session.id"] == session_id and attrs["user.id"] == "B-001"
    assert attrs["langfuse.trace.name"] == tracing.TRACE_NAME
    assert {s.context.trace_id for s in tree.spans} == {root.context.trace_id}
    assert all((s.attributes or {}).get("session.id") == session_id for s in tree.spans)
    hidden = routing_functions(build_graph())
    assert not [s.name for s in tree.spans if s.name in hidden or ".before_" in s.name or ".after_" in s.name]
    return root


async def test_recommendation_turn_is_one_readable_trace(core_client, exporter):
    sid = await prepare(core_client)
    finished(exporter)
    r = await runner_with(core_client, FakeGateway(decision("RECOMMEND"), [BAD, GOOD]))
    text = "Was würden Sie dem Kunden jetzt vorschlagen?"  # freie Formulierung → LLM-Router (feste Sätze: Regel)
    ev = await collect(r, sid, await r.message_input(sid, text, None))
    tree = Tree(finished(exporter))
    root = assert_one_turn(tree, sid)
    assert io(root, "input") == {"message": text}  # Beraternachricht statt Graph-State
    assert io(root, "output")["answer"] == of(ev, "result")[-1]["payload"]["text"]
    assert of(ev, "run_completed")[0]["trace_id"] == format(root.context.trace_id, "032x")

    gens = [s for s in tree.spans if (s.attributes or {})[TYPE] == "generation"]
    assert sorted(s.name for s in gens) == ["classify-intent", "write-explanation", "write-explanation"]
    assert {tree.parent(s).name for s in gens} == {"route_intent", "explain"}  # Generation direkt im Knoten

    [check_input] = tree.named("check-input")
    assert check_input.attributes[TYPE] == "guardrail" and tree.parent(check_input).name == "ingest_message"
    first, second = sorted(tree.named("check-explanation-guards"), key=lambda s: s.start_time)
    for guard in (first, second):
        assert guard.attributes[TYPE] == "guardrail" and tree.parent(guard).name == "check_explanation"
    assert io(first, "output")["passed"] is False and first.attributes[LEVEL] == "WARNING"
    assert {v["guard"] for v in io(first, "output")["violations"]} == {"G-03"}
    assert io(second, "output")["passed"] is True and second.attributes.get(LEVEL) != "WARNING"


async def test_qa_turn_nests_subagent_tools_and_citation_guard(core_client, mcp_toolbox, exporter):
    sid = await prepare(core_client)
    checkpointer = InMemorySaver()
    base = make_runner(offline_settings(), core_client, checkpointer)
    await collect(base, sid, await base.message_input(sid, S3, None))
    finished(exporter)
    qa = [AIMessage(content="", tool_calls=[{"name": "get_assessment", "args": {"product_ref": "Technologie-ETF C"},
                                             "id": "call-1", "type": "tool_call"}]),
          AIMessage(content="Technologie-ETF C ist nicht geeignet: R-01 (D > C) und R-07 (10 % < 30 %), "
                            "siehe DelVO 2017/565 Art. 54 Abs. 2 lit. a.")]
    r = await runner_with(core_client, FakeGateway(decision("QUESTION", refs=["Technologie-ETF C"]), qa=qa), checkpointer,
                          mcp_toolbox)
    await collect(r, sid, await r.message_input(sid, "Warum nicht der Technologie-ETF C?", None))
    tree = Tree(finished(exporter))
    assert_one_turn(tree, sid)
    [node] = tree.named("qa_agent")
    [sub] = tree.named("qa-subagent")
    assert sub.attributes[TYPE] == "agent" and tree.parent(sub) is node
    [tool] = tree.named("get_assessment")  # MCP tools/call
    assert tool.attributes[TYPE] == "tool" and tree.parent(tool) is sub
    assert "R-07" in json.dumps(io(tool, "output")) and io(tool, "input") == {"product_ref": "Technologie-ETF C"}
    answers = tree.named("answer-question")
    assert len(answers) == 2 and all(s.attributes[TYPE] == "generation" and tree.parent(s) is sub for s in answers)
    [guard] = tree.named("check-citations")
    assert guard.attributes[TYPE] == "guardrail" and tree.parent(guard) is node
    assert io(guard, "output") == {"passed": True, "problems": []}


async def test_hitl_turns_show_open_confirmation_and_decision(core_client, exporter):
    sid = await new_session(core_client)
    runner = make_runner(offline_settings(), core_client, InMemorySaver())
    await s2(runner, sid)
    traces = Tree(finished(exporter)).roots()
    assert len(traces) == 2  # Nachricht mit Notiz → Rückfrage; Entscheidung → Antwort: je Turn ein Trace
    asked, decided = sorted(traces, key=lambda s: s.start_time)
    assert io(asked, "input")["attachment"]["type"] == "note"
    assert io(asked, "output")["awaiting_confirmation"]["kind"] == "confirm_profile"
    assert json.loads(asked.attributes["langfuse.observation.metadata.status"]) == "INTERRUPTED"
    assert io(decided, "input")["decision"]["decision"] == "APPROVE"
    assert "Profil v4" in io(decided, "output")["answer"]


async def test_failed_turn_is_marked_as_error(core_client, exporter):
    sid = await new_session(core_client)
    runner = make_runner(offline_settings(), core_client, InMemorySaver())

    async def core_down(*_: Any, **__: Any) -> Any:
        raise RuntimeError("Core nicht erreichbar")

    core_client.profile = core_down
    events = [(ev.event, ev.data) async for ev in runner.run(sid, await runner.message_input(sid, S3, None))]
    assert events[-1][1]["status"] == "FAILED"
    [root] = Tree(finished(exporter)).roots()
    assert root.attributes[LEVEL] == "ERROR" and "Core nicht erreichbar" in io(root, "output")["error"]


def _span(name: str, scope: str, attributes: dict[str, Any] | None = None) -> ReadableSpan:
    return ReadableSpan(name=name, instrumentation_scope=InstrumentationScope(scope), attributes=attributes or {})


def test_export_filter_drops_duplicates_and_framework_internals(exporter):
    sdk = _span("anthropic.messages.create", tracing.ANTHROPIC_SDK_SCOPE, {"gen_ai.request.model": "claude-sonnet-5-5"})
    assert not tracing.export_span(sdk)  # Dublette der LangChain-Generation, ohne Ein-/Ausgabe
    for name in ("after_route", "fan_out"):
        assert not tracing.export_span(_span(name, tracing.LANGFUSE_SCOPE)), name
    assert not tracing.export_span(_span("GET /health", "opentelemetry.instrumentation.fastapi"))
    for name in ("route_intent", "classify-intent", "check-citations", "qa-subagent"):
        assert tracing.export_span(_span(name, tracing.LANGFUSE_SCOPE)), name


def test_resume_input_accepts_api_and_direct_shape():
    from advisory_agent.runner import turn_input

    assert turn_input(Command(resume={"abc123": {"decision": "REJECT"}})) == {"decision": {"decision": "REJECT"}}
    assert turn_input(Command(resume={"decision": "APPROVE"})) == {"decision": {"decision": "APPROVE"}}
    assert turn_input(None) == {"recover": "Fortsetzen ab dem letzten Checkpoint"}
