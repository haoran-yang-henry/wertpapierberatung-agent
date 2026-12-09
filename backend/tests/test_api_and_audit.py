from __future__ import annotations

from golden import run_s2, start_session


async def test_profile_endpoint(api):
    r = await api.get("/api/v1/clients/1024/profile")
    assert r.status_code == 200
    body = r.json()
    assert body["profile"]["version"] == 3 and body["validation"]["status"] == "VALID"
    assert body["profile"]["loss_capacity_eur"] == 20000


async def test_invalid_profile_returns_problem_json(api):
    r = await api.post("/api/v1/suitability/assessments", json={"client_id": "2048", "product_ids": ["prd-a"]})
    assert r.status_code == 409
    assert r.json()["type"].endswith("invariant-violation")


async def test_profile_and_assessment_calls_require_matching_session_customer(core, api):
    session_id = await start_session(core)
    profile = await api.get("/api/v1/clients/2048/profile", params={"session_id": session_id})
    extraction = await api.post("/api/v1/profiles/extractions", json={
        "session_id": session_id, "client_id": "2048", "note": "Test", "fields": [],
    })
    assessment = await api.post("/api/v1/suitability/assessments", json={
        "session_id": session_id, "client_id": "2048", "product_ids": ["prd-a"],
    })
    for response in (profile, extraction, assessment):
        assert response.status_code == 409
        assert response.json()["detail"] == "Sitzung gehört zu einem anderen Kunden"
    events = await api.get("/api/v1/audit/events", params={"session_id": session_id})
    assert [row["body"]["event_type"] for row in events.json()] == ["SESSION_STARTED"]


async def test_resolve_product_refs(api):
    for ref, pid in [("Warum nicht der Technologie-ETF C?", "prd-c"), ("Fonds A", "prd-a"), ("B", "prd-b"),
                     ("DE000DEMO0D5", "prd-d")]:
        assert (await api.get("/api/v1/products/resolve", params={"ref": ref})).json()["product_id"] == pid
    assert (await api.get("/api/v1/products/resolve", params={"ref": "Bitcoin"})).json()["status"] == "NONE"
    # Alias in längerem Namen desselben Produkts: ein Produkt. Zwei Produkte: keines still wählen (früher: das längere).
    nested = (await api.get("/api/v1/products/resolve", params={"ref": "Prüfe den Technologie-ETF C"})).json()
    assert nested["status"] == "MATCH" and nested["product_id"] == "prd-c"
    both = (await api.get("/api/v1/products/resolve",
                          params={"ref": "Prüfe Mischfonds B und Technologie-ETF C"})).json()
    assert both["status"] == "AMBIGUOUS" and both["candidates"] == ["Mischfonds B", "Technologie-ETF C"]


async def test_regulation_search(api):
    hits = (await api.post("/api/v1/regulations/search", json={"query": "Verlusttragfähigkeit Verluste tragen"})).json()
    assert hits and any("Art. 54 Abs. 2 lit. b" == h["locator"] for h in hits[:3])


async def test_ingestion_is_idempotent_and_search_respects_validity(api):
    url = "/api/v1/knowledge/documents"
    headers = {"Authorization": "Bearer dev-B-001"}
    chunk = {"id": "demo-dated-1", "kind": "regulation", "source": "Synthetische Richtlinie",
             "title": "Testdokument", "locator": "Kap. 90", "text": "Sonderstichwort Ratenprüfung",
             "version": "1", "valid_from": "2026-12-01", "valid_until": "2027-01-01"}
    assert (await api.post(url, json={"chunks": [chunk]})).status_code == 403
    for _ in range(2):
        assert (await api.post(url, headers=headers, json={"chunks": [chunk]})).status_code == 201
    changed = {**chunk, "text": "Anderer Inhalt"}
    assert (await api.post(url, headers=headers, json={"chunks": [changed]})).status_code == 409
    for day, expected in [("2026-11-30", False), ("2026-12-01", True), ("2027-01-01", False)]:
        result = await api.post("/api/v1/regulations/search", json={"query": "Sonderstichwort", "as_of": day})
        assert any(hit["id"] == chunk["id"] for hit in result.json()) == expected
    docs = (await api.get(url, headers=headers)).json()
    assert len([doc for doc in docs if doc["id"] == chunk["id"]]) == 1


async def test_audit_chain_valid_and_tamper_evident(core, api):
    sid = await start_session(core)
    await run_s2(core, sid)
    v = (await api.get("/api/v1/audit/verify")).json()
    assert v["valid"] and v["count"] >= 3
    log = core.memory[1]
    log._rows[1]["body"]["payload"]["to_version"] = 99  # Manipulation
    assert (await api.get("/api/v1/audit/verify")).json() == {"valid": False, "count": v["count"], "broken_at_seq": 2}


async def test_agent_event_types_are_whitelisted(api):
    ok = await api.post("/api/v1/audit/agent-events", json={"event_type": "AGENT_ROUTED", "payload": {"goal": "RECOMMEND"}})
    assert ok.status_code == 201
    bad = await api.post("/api/v1/audit/agent-events", json={"event_type": "DELETE_EVERYTHING"})
    assert bad.status_code == 422


async def test_sessions_of_client_newest_first(core, api):
    first, second = await start_session(core), await start_session(core, "20000")
    await core.sessions.start(client_id="2048", advisor_id="B-001", planned_amount_eur=None)
    listed = (await api.get("/api/v1/advisory-sessions", params={"client_id": "1024"})).json()
    assert [s["id"] for s in listed] == [second, first]
    assert listed[0]["planned_amount_eur"] in ("20000", 20000, "20000.00")
    assert (await api.get("/api/v1/advisory-sessions", params={"client_id": "9999"})).status_code == 404
    assert (await api.get(f"/api/v1/advisory-sessions/{first}")).json()["id"] == first


async def test_session_amount_changes_without_new_profile_version(core, api):
    """Anlagebetrag gehört zur Beratung: Änderung im Profilbereich, aber ohne neue Profilversion und mit Audit."""
    session_id = await start_session(core)
    url = f"/api/v1/advisory-sessions/{session_id}"
    changed = await api.patch(url, json={"planned_amount_eur": 80000})
    assert changed.status_code == 200 and float(changed.json()["planned_amount_eur"]) == 80000
    assert (await api.patch(url, json={"planned_amount_eur": 80000})).status_code == 200  # unverändert: kein Ereignis
    assert float((await api.patch(url, json={"planned_amount_eur": None})).json()["planned_amount_eur"] or 0) == 0
    for bad in ({"planned_amount_eur": 0}, {"planned_amount_eur": -5}, {}):
        assert (await api.patch(url, json=bad)).status_code == 422, bad
    assert (await api.patch("/api/v1/advisory-sessions/ses-unbekannt", json={"planned_amount_eur": 1})).status_code == 404
    events = [row["body"] for row in (await api.get("/api/v1/audit/events", params={"session_id": session_id})).json()]
    amounts = [(e["payload"]["previous_amount_eur"], e["payload"]["planned_amount_eur"]) for e in events
               if e["event_type"] == "SESSION_AMOUNT_CHANGED"]
    assert [tuple(float(x) if x is not None else None for x in pair) for pair in amounts] == [(50000, 80000), (80000, None)]
    assert all(e["actor"] == "B-001" for e in events if e["event_type"] == "SESSION_AMOUNT_CHANGED")
    assert (await api.get("/api/v1/clients/1024/profile")).json()["profile"]["version"] == 3
