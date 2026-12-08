"""Schreibende Core-Aufrufe: genau einmal wirksam mit Idempotency-Key (Wiederholung nach Abbruch oder Resume)."""

from __future__ import annotations

import asyncio

import httpx
import pytest

from advisory.config import Settings
from advisory.container import build_container
from advisory.main import create_app
from golden import AS_OF

SESSION = {"client_id": "1024", "advisor_id": "B-001", "planned_amount_eur": 50000}


async def _session_events(api, session_id: str) -> list[str]:
    return [e["body"]["event_type"] for e in (await api.get("/api/v1/audit/events",
                                                             params={"session_id": session_id})).json()]


async def test_same_key_replays_stored_response_without_second_write(api):
    headers = {"Idempotency-Key": "ses-test:task-1:0"}
    first = await api.post("/api/v1/advisory-sessions", json=SESSION, headers=headers)
    second = await api.post("/api/v1/advisory-sessions", json=SESSION, headers=headers)
    assert first.status_code == second.status_code == 201
    assert first.json() == second.json()
    assert "idempotent-replayed" not in first.headers and second.headers["idempotent-replayed"] == "true"
    assert await _session_events(api, first.json()["id"]) == ["SESSION_STARTED"]
    third = await api.post("/api/v1/advisory-sessions", json=SESSION)  # ohne Key: neuer Vorgang
    assert third.json()["id"] != first.json()["id"]


async def test_key_reused_for_other_request_is_rejected(api):
    headers = {"Idempotency-Key": "ses-test:task-2:0"}
    assert (await api.post("/api/v1/advisory-sessions", json=SESSION, headers=headers)).status_code == 201
    other = await api.post("/api/v1/advisory-sessions", json={**SESSION, "planned_amount_eur": 1}, headers=headers)
    assert other.status_code == 422 and other.json()["type"].endswith("idempotency-key-reused")


async def test_domain_rejection_is_stored_and_replayed(api):
    """Fachliche Ablehnungen sind Ergebnisse: Wiederholung liefert dieselbe Ablehnung, ohne neu zu prüfen."""
    headers = {"Idempotency-Key": "ses-test:task-3:0"}
    body = {"client_id": "2048", "product_ids": ["prd-a"]}
    first = await api.post("/api/v1/suitability/assessments", json=body, headers=headers)
    second = await api.post("/api/v1/suitability/assessments", json=body, headers=headers)
    assert first.status_code == second.status_code == 409
    assert first.json() == second.json() and second.headers["idempotent-replayed"] == "true"


async def test_parallel_duplicates_execute_once(api):
    headers = {"Idempotency-Key": "ses-test:task-4:0"}
    a, b = await asyncio.gather(*(api.post("/api/v1/advisory-sessions", json=SESSION, headers=headers)
                                  for _ in range(2)))
    assert a.json() == b.json()
    assert sorted(r.headers.get("idempotent-replayed", "") for r in (a, b)) == ["", "true"]
    assert await _session_events(api, a.json()["id"]) == ["SESSION_STARTED"]


async def test_technical_error_is_not_stored(core):
    """5xx wird nicht gespeichert: derselbe Key darf nach einem technischen Fehler erneut ausgeführt werden."""
    calls = 0
    original = core.sessions.start

    async def flaky(**kw):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise RuntimeError("Datenbankverbindung verloren")
        return await original(**kw)

    core.sessions.start = flaky
    app = create_app(container=core)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://core") as api:
        headers = {"Idempotency-Key": "ses-test:task-5:0"}
        assert (await api.post("/api/v1/advisory-sessions", json=SESSION, headers=headers)).status_code == 500
        retry = await api.post("/api/v1/advisory-sessions", json=SESSION, headers=headers)
        assert retry.status_code == 201 and "idempotent-replayed" not in retry.headers
    assert calls == 2


async def test_dev_reset_is_forbidden_in_prod():
    for env, expected in (("prod", 403), ("test", 200)):
        container = await build_container(Settings(core_storage="memory", as_of_date=AS_OF, app_env=env))
        app = create_app(container=container)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://core") as http:
            assert (await http.post("/api/v1/dev/reset")).status_code == expected, env



async def test_conditional_update_refuses_a_changed_document():
    from advisory.infrastructure.stores import MemoryDocumentStore
    from advisory.shared.kernel import InvariantViolation, NotFound

    store = MemoryDocumentStore()
    await store.insert("recommendation", "rec-1", {"status": "PROPOSED"})
    await store.update("recommendation", "rec-1", {"status": "CONFIRMED"}, expect={"status": "PROPOSED"})
    with pytest.raises(InvariantViolation):
        await store.update("recommendation", "rec-1", {"status": "CONFIRMED", "x": 1}, expect={"status": "PROPOSED"})
    with pytest.raises(NotFound):
        await store.update("recommendation", "rec-2", {}, expect={"status": "PROPOSED"})
