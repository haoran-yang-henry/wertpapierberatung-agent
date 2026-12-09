"""HTTP-Ebene des Agent Service: SSE über die echte FastAPI-App (ASGITransport, ohne Netz)."""

from __future__ import annotations

import json
import asyncio

import httpx
from langgraph.checkpoint.memory import InMemorySaver

from advisory_agent.main import create_app
from conftest import offline_settings


def parse_sse(text: str) -> list[tuple[str, dict]]:
    out = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        event, data = "message", []
        for line in block.split("\n"):
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data.append(line[5:].strip())
        if data:
            out.append((event, json.loads("\n".join(data))))
    return out


async def test_http_session_message_and_resume(core_client):
    app = create_app(offline_settings(), core=core_client, checkpointer=InMemorySaver())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent", timeout=30) as http:
        cfg = (await http.get("/agent/config")).json()
        assert cfg["llm_online"] is False and cfg["checkpointer"] == "InMemorySaver"
        assert "assess_product" in (await http.get("/agent/graph")).json()["mermaid"]
        s = (await http.post("/agent/sessions", json={"client_id": "1024", "planned_amount_eur": 50000})).json()
        sid = s["session"]["id"]
        assert s["validation"]["status"] == "VALID"
        too_long = await http.post(f"/agent/sessions/{sid}/messages", json={"text": "a" * 4001})
        assert too_long.status_code == 413 and too_long.headers["content-type"] == "application/problem+json"
        state = (await http.get(f"/agent/sessions/{sid}")).json()
        assert state["profile"]["version"] == 3 and state["validation"]["status"] == "VALID"
        assert state["interrupts"] == []
        note = (await http.get("/static/demo/kunde-1024-2026-12-08.md")).text
        r = await http.post(f"/agent/sessions/{sid}/messages", json={"text": "", "attachment": {"type": "note", "text": note}})
        assert r.headers["content-type"].startswith("text/event-stream")
        events = parse_sse(r.text)
        assert events[0][0] == "run_started" and events[-1][0] == "run_completed"
        intr = next(d for e, d in events if e == "interrupt")
        state = (await http.get(f"/agent/sessions/{sid}")).json()
        assert state["interrupts"][0]["interrupt_id"] == intr["interrupt_id"]  # überlebt einen Seiten-Reload
        assert state["validation"]["status"] == "INVALID"  # der offene Konflikt gilt schon vor dem Resume
        assert (await http.post(f"/agent/sessions/{sid}/messages", json={"text": "Was sagt Art. 54?"})).status_code == 409
        resume_url = f"/agent/sessions/{sid}/resume"
        assert (await http.post(resume_url, json={"interrupt_id": "stale", "decision": "APPROVE"})).status_code == 409
        conflict = next(c for c in intr["changes"] if c["status"] == "CONFLICT")
        decision = {"interrupt_id": intr["interrupt_id"], "decision": "APPROVE", "decisions": [
            {"change_id": conflict["change_id"], "action": "REJECT", "comment": "bleibt 10 Jahre"}]}
        responses = await asyncio.gather(http.post(resume_url, json=decision), http.post(resume_url, json=decision))
        assert sorted(response.status_code for response in responses) == [200, 409]
        r = next(response for response in responses if response.status_code == 200)
        events = parse_sse(r.text)
        assert next(d for e, d in events if e == "profile")["profile"]["version"] == 4
        state = (await http.get(f"/agent/sessions/{sid}")).json()
        assert state["profile"]["version"] == 4 and state["validation"]["status"] == "VALID"
        assert state["interrupts"] == []
        assert (await http.post(f"/agent/sessions/{sid}/resume", json={})).status_code == 409  # nichts offen
        audit = (await http.get("/agent/audit", params={"session_id": sid})).json()
        assert audit["verify"]["valid"] and audit["events"]
        timeline = (await http.get(f"/agent/sessions/{sid}/events")).json()
        assert len([e for e in timeline if e["body"]["event_type"] == "HITL_DECIDED"]) == 1
        assert any(e["body"]["payload"].get("steps") for e in timeline)
        restored = (await http.get(f"/agent/sessions/{sid}?include_results=true")).json()
        assert restored["results"]["extraction"]["id"] == restored["values"]["extraction"]["id"]


async def test_amount_changes_in_profile_area_and_invalidates_results(core_client):
    """Anlagebetrag im Profilbereich ändern: keine neue Profilversion, aber keine Empfehlung zum alten Betrag mehr."""
    app = create_app(offline_settings(), core=core_client, checkpointer=InMemorySaver())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent", timeout=30) as http:
        started = await http.post("/agent/sessions", json={"client_id": "1024", "planned_amount_eur": 50000})
        sid = started.json()["session"]["id"]
        first = parse_sse((await http.post(f"/agent/sessions/{sid}/messages", json={"text": "Welche Produkte passen?"})).text)
        rec = next(d["payload"] for e, d in first if e == "result" and d["type"] == "recommendation")
        assert float(rec["planned_amount_eur"]) == 50000

        for bad in ({"planned_amount_eur": 0}, {}):
            assert (await http.patch(f"/agent/sessions/{sid}", json=bad)).status_code == 422
        changed = await http.patch(f"/agent/sessions/{sid}", json={"planned_amount_eur": 20000})
        assert changed.status_code == 200 and float(changed.json()["session"]["planned_amount_eur"]) == 20000
        assert (await http.get(f"/agent/sessions/{sid}")).json()["profile"]["version"] == 3  # Profil unverändert

        again = parse_sse((await http.post(f"/agent/sessions/{sid}/messages", json={"text": "Welche Produkte passen?"})).text)
        steps = {s["id"]: s for s in next(d for e, d in again if e == "plan")["steps"]}
        assert "assess_product" in steps and "explain" in steps  # Prüfung und Begründung zum neuen Betrag
        assert "note" not in steps["recommend"]  # Plan = Ablauf: nicht „wiederverwendet“
        new_rec = next(d["payload"] for e, d in again if e == "result" and d["type"] == "recommendation")
        assert new_rec["id"] != rec["id"] and float(new_rec["planned_amount_eur"]) == 20000
        done = [d for e, d in again if e == "step_completed" and d["node"] == "recommend"]
        assert done and "wiederverwendet" not in done[0].get("summary", "")


async def test_documentation_download_passes_the_core_document_through(core_client):
    """Beratungsdokumentation: Der Agent reicht die HTML-Datei des Core unverändert durch – auch in der englischen
    Oberfläche deutsch (formales Dokument); Fehler des Core bleiben problem+json."""
    import re

    app = create_app(offline_settings(), core=core_client, checkpointer=InMemorySaver())
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent", timeout=30) as http:
        sid = (await http.post("/agent/sessions", json={"client_id": "1024", "planned_amount_eur": 50000})).json()["session"]["id"]
        r = await http.get(f"/agent/sessions/{sid}/documentation", headers={"accept-language": "en"})
        assert r.status_code == 200 and r.headers["content-type"] == "text/html; charset=utf-8"
        assert re.fullmatch(rf'attachment; filename="Beratungsdokumentation_Kunde-1024_[\d-]+_{sid}\.html"',
                            r.headers["content-disposition"])
        assert '<html lang="de">' in r.text and "Keine Prüfung in dieser Sitzung" in r.text
        missing = await http.get("/agent/sessions/ses-unknown/documentation")
        assert missing.status_code == 404 and missing.headers["content-type"] == "application/problem+json"
