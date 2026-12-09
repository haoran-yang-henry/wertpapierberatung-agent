"""Durable Execution: Verbindungsabbruch, Wiederanhängen, Absturz nach Core-Commit, Sperre über Prozessgrenzen.

Die Abbruch-Tests laufen gegen einen echten uvicorn-Server (TCP), weil httpx' ASGITransport Antworten puffert und
einen Verbindungsabbruch mitten im Stream nicht nachbilden kann.
"""

from __future__ import annotations

import asyncio
import json
import os
import random
import socket
from contextlib import aclosing
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi.sse import ServerSentEvent
from langchain_core.messages import AIMessage
from langchain_core.runnables import RunnableLambda
from langgraph.checkpoint.memory import InMemorySaver

from advisory_agent.core_client import CoreError
from advisory_agent.llm import regex_extract
from advisory_agent.main import create_app, make_runner
from advisory_agent.runs import MemorySessionLock, PgSessionLock, RunManager, SessionBusy
from conftest import offline_settings
from test_graph_flows import NOTE, S3, new_session, s2
from test_llm_paths import FakeGateway, decision

SELECT = "30.000 € in Fonds A, 20.000 € in Mischfonds B"


# --------------------------------------------------------------------------- Hilfen


@pytest.fixture
async def live(core_client):
    """Agent-App auf einem freien Port; der Core läuft in-process (ASGITransport) dahinter."""
    original = core_client.assess

    async def slow_assess(*a: Any, **kw: Any) -> Any:  # macht den Lauf lang genug, um mittendrin abzubrechen
        await asyncio.sleep(0.05)
        return await original(*a, **kw)

    core_client.assess = slow_assess
    app = create_app(offline_settings(), core=core_client, checkpointer=InMemorySaver())
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="off"))
    task = asyncio.create_task(server.serve())
    while not server.started:
        await asyncio.sleep(0.01)
    async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=30) as http:
        yield app, http
    server.should_exit = True
    await task


async def read_sse(response: httpx.Response, stop_after: str | None = None, nth: int = 1) -> list[tuple[int, str, Any]]:
    """Liest SSE-Ereignisse (id, event, data); bricht nach dem n-ten ``stop_after`` ab (= Browser schließt)."""
    events: list[tuple[int, str, Any]] = []
    fields: dict[str, str] = {}
    async for line in response.aiter_lines():
        if line.startswith(":"):
            continue
        if line:
            key, _, value = line.partition(":")
            fields[key] = value.lstrip()
            continue
        if "data" in fields:
            events.append((int(fields.get("id", 0)), fields.get("event", "message"), json.loads(fields["data"])))
            if stop_after and [e for _, e, _ in events].count(stop_after) >= nth:
                break
        fields = {}
    return events


async def start_session(http: httpx.AsyncClient) -> str:
    return (await http.post("/agent/sessions", json={"client_id": "1024", "planned_amount_eur": 50000})).json()[
        "session"]["id"]


# --------------------------------------------------------------------------- Verbindungsabbruch


@pytest.mark.parametrize("stop_after, nth", [("run_started", 1), ("step_completed", 4), ("step_completed", 9),
                                             ("step_completed", 12)])
async def test_disconnect_at_any_stage_does_not_stop_the_run(live, stop_after, nth):
    app, http = live
    sid = await start_session(http)
    async with http.stream("POST", f"/agent/sessions/{sid}/messages", json={"text": S3}) as r:
        seen = await read_sse(r, stop_after, nth)  # Verbindung wird hier geschlossen
    run_id = seen[0][2]["run_id"]
    async with http.stream("GET", f"/agent/sessions/{sid}/runs/{run_id}/events",
                           headers={"Last-Event-ID": str(seen[-1][0])}) as r:
        rest = await read_sse(r)
    ids = [i for i, _, _ in seen + rest]
    assert ids == list(range(1, len(ids) + 1))  # lückenlos, keine Doppelten
    assert rest[-1][1] == "run_completed" and rest[-1][2]["status"] == "COMPLETED"
    state = (await http.get(f"/agent/sessions/{sid}")).json()
    assert state["values"]["recommendation"]["status"] == "PROPOSED"
    assert state["run"]["active"] is False and state["recoverable"] is False
    types = [e["body"]["event_type"] for e in (await http.get(f"/agent/sessions/{sid}/events")).json()]
    assert types.count("RECOMMENDATION_PROPOSED") == 1 and types.count("AGENT_RUN_COMPLETED") == 1


async def test_disconnect_after_resume_still_confirms(live):
    app, http = live
    sid = await start_session(http)
    for text in (S3, SELECT):
        async with http.stream("POST", f"/agent/sessions/{sid}/messages", json={"text": text}) as r:
            events = await read_sse(r)
    intr = next(d for _, e, d in events if e == "interrupt")
    async with http.stream("POST", f"/agent/sessions/{sid}/resume",
                           json={"interrupt_id": intr["interrupt_id"], "decision": "APPROVE"}) as r:
        await read_sse(r, "run_started")
    await app.state.runs.wait_idle()
    state = (await http.get(f"/agent/sessions/{sid}")).json()
    assert state["values"]["recommendation"]["status"] == "CONFIRMED" and state["interrupts"] == []


async def test_reattach_to_unknown_run_is_404(live):
    _, http = live
    sid = await start_session(http)
    assert (await http.get(f"/agent/sessions/{sid}/runs/run-unbekannt/events")).status_code == 404


# --------------------------------------------------------------------------- Absturz nach Core-Commit


async def test_lost_core_response_is_recovered_exactly_once(core_client):
    """Der Core committet die Bestätigung, die Antwort geht verloren (z. B. Netz, Neustart). Fortsetzen wiederholt
    den Knoten mit derselben Task-ID → derselbe Idempotency-Key → der Core liefert die gespeicherte Antwort."""
    original, calls = core_client.confirm, []

    async def lossy_confirm(*a: Any, **kw: Any) -> Any:
        response = await original(*a, **kw)
        calls.append(response)
        if len(calls) == 1:
            raise CoreError(503, {"detail": "Antwort verloren"})
        return response

    core_client.confirm = lossy_confirm
    app = create_app(offline_settings(), core=core_client, checkpointer=InMemorySaver())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent", timeout=30) as http:
        sid = await start_session(http)
        await http.post(f"/agent/sessions/{sid}/messages", json={"text": S3})
        r = await http.post(f"/agent/sessions/{sid}/messages", json={"text": SELECT})
        intr = next(d for e, d in parse(r.text) if e == "interrupt")
        r = await http.post(f"/agent/sessions/{sid}/resume",
                            json={"interrupt_id": intr["interrupt_id"], "decision": "APPROVE"})
        assert parse(r.text)[-1][1]["status"] == "FAILED"
        state = (await http.get(f"/agent/sessions/{sid}")).json()
        assert state["next"] == ["recheck_and_confirm"] and state["recoverable"] is True
        blocked = await http.post(f"/agent/sessions/{sid}/messages", json={"text": "Was sagt Art. 54?"})
        assert blocked.status_code == 409 and "fortsetzen" in blocked.json()["detail"]  # nichts still verwerfen

        r = await http.post(f"/agent/sessions/{sid}/recover")
        events = parse(r.text)
        assert events[0][1]["recover"] is True and events[-1][1]["status"] == "COMPLETED"
        assert "R-03P" in next(d for e, d in events if e == "result" and d["type"] == "answer")["payload"]["text"]
        state = (await http.get(f"/agent/sessions/{sid}")).json()
        assert state["values"]["recommendation"]["status"] == "CONFIRMED" and state["recoverable"] is False
        assert (await http.post(f"/agent/sessions/{sid}/recover")).status_code == 409  # nichts mehr offen
    assert len(calls) == 2 and calls[0] == calls[1]  # zweiter Aufruf = gespeicherte Antwort
    types = [e["body"]["event_type"] for e in await core_client.audit_events(sid)]
    assert types.count("RECOMMENDATION_CONFIRMED") == 1


async def test_llm_result_is_reused_when_extraction_node_is_replayed(core_client):
    """LLM-Aufruf als @task: nach Absturz zwischen Core-Commit und Checkpoint wird das LLM nicht erneut gefragt."""
    llm_calls = 0

    def extraction(_: Any) -> AIMessage:
        nonlocal llm_calls
        llm_calls += 1
        result = regex_extract(NOTE)
        for f in result.fields:
            f.confidence = round(random.random(), 6)  # jede LLM-Antwort ist anders
        return AIMessage(result.model_dump_json())  # wie produktiv: JSON als Text der einen Generation

    gateway = FakeGateway(decision("EXTRACT_PROFILE"))
    gateway.structured = lambda task, schema: RunnableLambda(extraction)  # type: ignore[method-assign]
    original, recorded = core_client.record_extraction, []

    async def lossy_record(**body: Any) -> Any:
        response = await original(**body)
        recorded.append(response)
        if len(recorded) == 1:
            raise CoreError(503, {"detail": "Antwort verloren"})
        return response

    core_client.record_extraction = lossy_record
    runner = make_runner(offline_settings(), core_client, InMemorySaver())
    runner.ctx.llm = gateway
    sid = await new_session(core_client)
    payload = await runner.message_input(sid, "", {"type": "note", "text": NOTE})
    first = [(ev.event, ev.data) async for ev in runner.run(sid, payload)]
    assert first[-1][1]["status"] == "FAILED"
    second = [(ev.event, ev.data) async for ev in runner.run(sid, None)]
    assert any(e == "interrupt" for e, _ in second)
    assert llm_calls == 1 and recorded[0]["id"] == recorded[1]["id"]
    types = [e["body"]["event_type"] for e in await core_client.audit_events(sid)]
    assert types.count("PROFILE_EXTRACTION_RECORDED") == 1


def parse(text: str) -> list[tuple[str, Any]]:
    from test_api_sse import parse_sse
    return parse_sse(text)


# --------------------------------------------------------------------------- Sperre über Prozessgrenzen

PG_URL = os.environ.get("TEST_DATABASE_URL")


class _SlowReleaseLock:
    """Wie Postgres: die Freigabe braucht I/O (await). Dazwischen kann der Client schon den nächsten Lauf senden."""

    def __init__(self) -> None:
        self._inner = MemorySessionLock()

    async def acquire(self, session_id: str):
        lease = await self._inner.acquire(session_id)

        class _Lease:
            async def release(self) -> None:
                await asyncio.sleep(0.05)
                await lease.release()

        return _Lease()

    async def is_locked(self, session_id: str) -> bool:
        return await self._inner.is_locked(session_id)


async def test_session_is_free_as_soon_as_the_stream_has_ended():
    """Regression (E2E mit Postgres): wer das Stream-Ende sieht, darf sofort weiterschreiben – kein 409 „belegt"."""

    async def drive(session_id: str, payload: Any, run_id: str):
        yield ServerSentEvent(event="run_completed", data={"run_id": run_id, "status": "COMPLETED"})

    async def prepare() -> dict[str, Any]:
        return {}

    runs = RunManager(drive, _SlowReleaseLock())
    first = await runs.start("ses-race", prepare, kind="message")
    assert [ev.event async for ev in first.follow()] == ["run_completed"]
    await runs.start("ses-race", prepare, kind="message")  # vorher: SessionBusy, weil die Sperre noch gehalten wurde
    await runs.wait_idle()


async def _payload(value: dict[str, Any]) -> dict[str, Any]:
    return value


async def _until(run, event: str) -> None:
    async with aclosing(run.follow()) as events:
        async for ev in events:
            if ev.event == event:
                return


async def test_resume_right_after_interrupt_waits_for_the_run_to_settle():
    """Regression (durability.spec.js mit Postgres, sporadisch 409): Der Berater bestätigt direkt nach ``interrupt``,
    während der Lauf noch Audit, Protokoll und Freigabe erledigt. Der neue Lauf wartet jetzt auf das Ende des alten."""
    bookkeeping = asyncio.Event()

    async def drive(session_id: str, payload: Any, run_id: str):
        if not payload.get("resume"):
            yield ServerSentEvent(event="interrupt", data={"interrupt_id": "i-1", "kind": "confirm_selection"})
            await bookkeeping.wait()  # HITL_REQUESTED, AGENT_RUN_COMPLETED, Trace …
        yield ServerSentEvent(event="run_completed", data={"run_id": run_id, "status": "COMPLETED"})

    runs = RunManager(drive, _SlowReleaseLock())
    first = await runs.start("ses-hitl", lambda: _payload({}), kind="message")
    await _until(first, "interrupt")
    resume = asyncio.create_task(runs.start("ses-hitl", lambda: _payload({"resume": True}), kind="resume"))
    await asyncio.sleep(0.02)
    assert not resume.done()  # vorher: sofort SessionBusy → 409 „In dieser Sitzung läuft bereits eine Anfrage“
    bookkeeping.set()
    second = await resume
    assert first.done and [ev.event async for ev in second.follow()] == ["run_completed"]
    await runs.wait_idle()


@pytest.mark.parametrize("last", ["step_started", "interrupt"])
async def test_busy_session_is_still_rejected(last):
    """Arbeitet der Graph noch (step_started) oder dauert der Abschluss länger als settle_timeout: weiter 409."""
    release = asyncio.Event()

    async def drive(session_id: str, payload: Any, run_id: str):
        yield ServerSentEvent(event=last, data={})
        await release.wait()
        yield ServerSentEvent(event="run_completed", data={"run_id": run_id, "status": "COMPLETED"})

    runs = RunManager(drive, MemorySessionLock(), settle_timeout=0.05)
    first = await runs.start("ses-busy", lambda: _payload({}), kind="message")
    await _until(first, last)
    with pytest.raises(SessionBusy):
        await runs.start("ses-busy", lambda: _payload({}), kind="message")
    release.set()
    await runs.wait_idle()


@pytest.mark.skipif(not PG_URL, reason="TEST_DATABASE_URL nicht gesetzt (Postgres-Integrationstests)")
async def test_session_lock_is_exclusive_across_processes():
    agent_a, agent_b = PgSessionLock(PG_URL), PgSessionLock(PG_URL)  # zwei Prozesse, eigene Verbindungen
    lease = await agent_a.acquire("ses-lock-test")
    try:
        with pytest.raises(SessionBusy):
            await agent_b.acquire("ses-lock-test")
        assert await agent_b.is_locked("ses-lock-test")
        other = await agent_b.acquire("ses-andere-sitzung")  # andere Sitzungen sind frei
        await other.release()
    finally:
        await lease.release()
    assert not await agent_b.is_locked("ses-lock-test")
    lease = await agent_b.acquire("ses-lock-test")
    await lease.release()


async def test_open_interrupt_from_s2_still_blocks_new_messages(core_client):
    """Regression: neue Nachrichten bleiben gesperrt, solange eine Bestätigung offen ist."""
    app = create_app(offline_settings(), core=core_client, checkpointer=InMemorySaver())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent", timeout=30) as http:
        sid = await start_session(http)
        await http.post(f"/agent/sessions/{sid}/messages", json={"text": "", "attachment": {"type": "note",
                                                                                            "text": NOTE}})
        assert (await http.post(f"/agent/sessions/{sid}/messages", json={"text": S3})).status_code == 409
        state = (await http.get(f"/agent/sessions/{sid}")).json()
        assert state["interrupts"] and state["recoverable"] is False
    assert s2  # Import für die Lesbarkeit der Szenarien (S2 = Notiz mit Konflikt)
