"""Gesprächsverlauf je Sitzung (Mehrturn-Speicher) und Graph-Topologie für das Berater-Cockpit."""

from __future__ import annotations

import os
import uuid
from decimal import Decimal

import httpx
import pytest
from langgraph.checkpoint.memory import InMemorySaver

from advisory_agent.graph.topology import KINDS, LANES, graph_view
from advisory_agent.main import _postgres_checkpointer, create_app, make_runner
from advisory_agent.transcript import MemoryTranscript, PgTranscript, record
from conftest import offline_settings
from test_api_sse import parse_sse

S3 = "Welche Anlageprodukte passen zur Risikoklasse C und den Nachhaltigkeitspräferenzen des Kunden?"


async def test_memory_transcript_groups_runs_and_skips_tokens():
    store = MemoryTranscript()
    await record(store, "s1", "r1", "run_started", {"input": {"message": "Hallo"}})
    await record(store, "s1", "r1", "token", {"node": "qa_agent", "text": "Hal"})  # flüchtig
    await record(store, "s1", "r1", "plan", {"intent": "SMALLTALK", "steps": []})
    await record(store, "s1", "r1", "run_completed", {"status": "COMPLETED"})
    await record(store, "s1", "r2", "run_started", {"resume": True, "input": {"decision": "APPROVE"}})
    await record(store, "s1", "r2", "run_completed", {"status": "COMPLETED"})
    await record(store, "s2", "r3", "run_started", {"input": {"message": "andere Sitzung"}})
    runs = await store.runs("s1")
    assert [r["run_id"] for r in runs] == ["r1", "r2"]
    assert [e["event"] for e in runs[0]["events"]] == ["run_started", "plan", "run_completed"]
    summaries = await store.summaries(["s1"])
    assert set(summaries) == {"s1"}
    assert summaries["s1"] | {"last_activity_at": None} == {
        "turns": 1, "title": "Hallo", "intents": ["SMALLTALK"], "last_status": "COMPLETED", "last_activity_at": None}


async def test_session_history_replays_in_order(core_client):
    """Was der Berater live gesehen hat, kommt nach Neuladen in derselben Reihenfolge zurück – ohne Token-Deltas."""
    app = create_app(offline_settings(), core=core_client, checkpointer=InMemorySaver())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent", timeout=30) as http:
        older = (await http.post("/agent/sessions", json={"client_id": "1024", "planned_amount_eur": 50000})).json()
        sid = (await http.post("/agent/sessions", json={"client_id": "1024", "planned_amount_eur": 50000})).json()
        sid, older = sid["session"]["id"], older["session"]["id"]
        first = parse_sse((await http.post(f"/agent/sessions/{sid}/messages", json={"text": S3})).text)
        second = parse_sse((await http.post(f"/agent/sessions/{sid}/messages",
                                            json={"text": "Warum nicht der Technologie-ETF C?"})).text)
        runs = (await http.get(f"/agent/sessions/{sid}/transcript")).json()
        assert [r["run_id"] for r in runs] == [first[0][1]["run_id"], second[0][1]["run_id"]]
        assert [(e["event"], e["data"]) for e in runs[0]["events"]] == [(e, d) for e, d in first if e != "token"]
        started = runs[0]["events"][0]["data"]
        assert started["input"]["message"] == S3 and started["started_at"]
        assert (await http.get(f"/agent/sessions/{older}/transcript")).json() == []
        assert (await http.get("/agent/sessions/ses-unbekannt/transcript")).status_code == 404

        listed = (await http.get("/agent/clients/1024/sessions")).json()
        assert [s["id"] for s in listed] == [sid, older]  # neueste zuerst
        assert listed[0]["turns"] == 2 and listed[0]["title"] == S3
        assert listed[0]["intents"] == ["RECOMMEND", "QUESTION"] and listed[0]["last_status"] == "COMPLETED"
        assert listed[1]["turns"] == 0 and listed[1]["title"] is None


async def test_note_attachment_is_stored_as_preview_only(core_client):
    app = create_app(offline_settings(), core=core_client, checkpointer=InMemorySaver())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent", timeout=30) as http:
        sid = (await http.post("/agent/sessions", json={"client_id": "1024"})).json()["session"]["id"]
        note = (await http.get("/static/demo/kunde-1024-2026-12-08.md")).text
        await http.post(f"/agent/sessions/{sid}/messages", json={"text": "", "attachment": {"type": "note", "text": note}})
        [run] = (await http.get(f"/agent/sessions/{sid}/transcript")).json()
        attachment = run["events"][0]["data"]["input"]["attachment"]
        assert attachment["type"] == "note" and attachment["chars"] == len(note) and len(attachment["preview"]) <= 280
        assert "text" not in attachment  # die volle Notiz liegt im Core (Extraktion), nicht im Anzeigeverlauf
        assert run["events"][-1]["data"]["status"] == "INTERRUPTED"
        assert any(e["event"] == "interrupt" for e in run["events"])
        [listed] = [s for s in (await http.get("/agent/clients/1024/sessions")).json() if s["id"] == sid]
        assert listed["title"] == "Gesprächsnotiz (F01)" and listed["last_status"] == "INTERRUPTED"


def test_topology_covers_every_compiled_node(core_client):
    graph = make_runner(offline_settings(), core_client, InMemorySaver()).graph
    view = graph_view(graph)
    compiled = set(graph.get_graph().nodes)
    ids = {n["id"] for n in view["nodes"]}
    assert ids == compiled
    for n in view["nodes"]:
        assert n["kind"] in KINDS and n["pos"] is not None and n["label"], n
    assert {(e["source"], e["target"]) for e in view["edges"]} == {
        (e.source, e.target) for e in graph.get_graph().edges}
    assert [lane["title"] for lane in view["lanes"]] == [lane["title"] for lane in LANES]
    kinds = {n["id"]: n["kind"] for n in view["nodes"]}
    assert kinds["route_intent"] == "llm" and kinds["qa_agent"] == "agent" and kinds["research_assessment"] == "retrieval"
    assert kinds["assess_product"] == "rule" and kinds["confirm_selection"] == "hitl"


PG_URL = os.environ.get("TEST_DATABASE_URL")


@pytest.mark.skipif(not PG_URL, reason="TEST_DATABASE_URL nicht gesetzt (Postgres-Integrationstests)")
async def test_pg_transcript_survives_restart():
    """Neuer Prozess, gleiche Datenbank: der Verlauf ist noch da (agent.transcript neben den Checkpoints)."""
    sid = f"ses-transcript-{uuid.uuid4().hex[:8]}"
    _, pool = await _postgres_checkpointer(offline_settings(database_url=PG_URL))
    try:
        store = PgTranscript(pool)
        await store.setup()
        await store.setup()  # idempotent
        await record(store, sid, "r1", "run_started", {"input": {"message": "Hallo €"}, "amount": Decimal("1.5")})
        await record(store, sid, "r1", "token", {"text": "x"})
        await record(store, sid, "r1", "run_completed", {"status": "COMPLETED"})
    finally:
        await pool.close()
    _, pool = await _postgres_checkpointer(offline_settings(database_url=PG_URL))
    try:
        store = PgTranscript(pool)
        [run] = await store.runs(sid)
        assert [e["event"] for e in run["events"]] == ["run_started", "run_completed"]
        assert run["events"][0]["data"] == {"input": {"message": "Hallo €"}, "amount": "1.5"}
        summary = (await store.summaries([sid, "ses-ohne-verlauf"]))
        assert set(summary) == {sid} and summary[sid]["turns"] == 1 and summary[sid]["last_status"] == "COMPLETED"
    finally:
        await pool.close()


async def test_architecture_view_reports_live_status_and_mcp_tools(core_client, mcp_toolbox):
    """Folie 7 im Cockpit: Status aus Konfiguration und Core, Lese-Tools live vom MCP-Server (tools/list)."""
    app = create_app(offline_settings(), core=core_client, checkpointer=InMemorySaver(), mcp=mcp_toolbox)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent") as http:
        config = (await http.get("/agent/config")).json()
        system = (await http.get("/agent/system")).json()
        options = (await http.get("/agent/profile/options")).json()
    assert config["api"] == system["api"] == 2
    status = {item["name"]: item["status"] for layer in system["layers"] for item in layer["items"]}
    assert status["LLM Service"] == "off" and status["Vektorindex"] == "off"
    assert status["Capability Interface"] == "active" and status["Agent Orchestrator"] == "active"
    assert status["Zielmarktdaten (EMT)"] == "demo" and status["Audit Trail"] == "active" and status["IAM"] == "planned"
    tool = next(t for t in system["tools"] if t["name"] == "search_regulations")
    assert tool["inputSchema"] == {"type": "object", "properties": {"query": {"title": "Query", "type": "string"}},
                                   "required": ["query"], "title": "search_regulationsArguments"}  # wie vom Server
    assert all(t["annotations"]["readOnlyHint"] for t in system["tools"])
    assert {t["name"] for t in system["tools"]} >= {"get_rules", "get_assessment"}
    assert all(t["source"].startswith("Core-API") for t in system["tools"])
    assert {s["prompt"] for s in system["skills"]} >= {"router@4", "extraction@1", "qa@2"}
    assert "Kapitalerhalt" in options["objectives"]


async def test_architecture_view_shows_unreachable_mcp_server(core_client):
    app = create_app(offline_settings(), core=core_client, checkpointer=InMemorySaver())  # MCP-URL ohne Server
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent") as http:
        system = (await http.get("/agent/system")).json()
    capability = next(item for layer in system["layers"] for item in layer["items"] if item["name"] == "Capability Interface")
    assert capability["status"] == "off" and "nicht erreichbar" in capability["detail"] and system["tools"] == []


async def test_plus_menu_lists_mcp_servers_skills_and_plugins(core_client, mcp_toolbox):
    """„+“-Menü: MCP-Server live (tools/list), Skills mit Prompt-Version, vorbereitete Erweiterungen nur nach Freigabe."""
    app = create_app(offline_settings(), core=core_client, checkpointer=InMemorySaver(), mcp=mcp_toolbox)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent") as http:
        ext = (await http.get("/agent/extensions")).json()
    servers = {s["id"]: s for s in ext["mcp_servers"]}
    assert servers["advisory-core"]["status"] == "active" and "get_rules" in servers["advisory-core"]["tools"]
    assert {s["status"] for sid, s in servers.items() if sid != "advisory-core"} == {"planned"}
    assert all(s["access"] == "read" for s in ext["mcp_servers"])  # Schreiben nie über MCP
    skills = {s["id"]: s for s in ext["skills"]}
    assert skills["router@4"]["source"] == "eingebaut" and skills["router@4"]["status"] == "off"  # offline: Vorlagen
    assert skills["geeignetheitserklaerung"]["status"] == "prepared"  # SKILL.md erkannt, nicht ausgeführt
    [plugin] = ext["plugins"]
    assert plugin["status"] == "planned" and set(plugin["mcp_servers"]) <= set(servers)
    assert set(plugin["skills"]) <= set(skills) and "Freigabe" in ext["governance"]


async def test_plus_menu_survives_unreachable_mcp_server(core_client):
    app = create_app(offline_settings(), core=core_client, checkpointer=InMemorySaver())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent") as http:
        ext = (await http.get("/agent/extensions")).json()
    core_server = next(s for s in ext["mcp_servers"] if s["id"] == "advisory-core")
    assert core_server["status"] == "off" and core_server["tools"] == [] and ext["skills"]


def test_offline_router_splits_product_mentions_in_questions():
    from advisory_agent.llm import keyword_route
    compare = keyword_route("Vergleiche Nachhaltigkeitsfonds A und Mischfonds B.")
    assert compare.intent == "QUESTION" and compare.product_refs == ["Vergleiche Nachhaltigkeitsfonds A", "Mischfonds B."]
    assert keyword_route("Was bedeutet Risikoklasse C?").intent == "QUESTION"
