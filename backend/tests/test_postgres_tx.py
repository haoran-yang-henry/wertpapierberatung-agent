"""Gegen echtes Postgres (TEST_DATABASE_URL): eine Transaktion je Request und Idempotenz über Prozessgrenzen.

Lokal: TEST_DATABASE_URL=postgresql://advisor:advisor@localhost:5432/advisor_test uv run pytest -q
Die Datenbank legt conftest.py (Projektwurzel) bei Bedarf an; die Demo-Datenbank bleibt unberührt.
"""

from __future__ import annotations

import asyncio
import os

import httpx
import pytest

from advisory.config import Settings
from advisory.container import Container, build_container
from advisory.main import create_app
from golden import AS_OF

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL, reason="TEST_DATABASE_URL nicht gesetzt (Postgres-Integrationstests)")
SESSION = {"client_id": "1024", "advisor_id": "B-001", "planned_amount_eur": 50000}


async def _container() -> Container:
    return await build_container(Settings(core_storage="postgres", database_url=URL, as_of_date=AS_OF, app_env="test"))


@pytest.fixture
async def pg_core():
    core = await _container()
    await core.reset()
    yield core
    await core.close()


def _client(core: Container) -> httpx.AsyncClient:
    transport = httpx.ASGITransport(app=create_app(container=core), raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="http://core")


async def _counts(core: Container) -> tuple[int, int]:
    async with core.pool.connection() as conn:
        docs = (await (await conn.execute("SELECT count(*) AS n FROM advisory.aggregate")).fetchone())["n"]
        events = (await (await conn.execute("SELECT count(*) AS n FROM audit.audit_event")).fetchone())["n"]
    return docs, events


async def test_technical_error_rolls_back_business_write_and_audit_event(pg_core):
    async def fails_after_audit(event):  # läuft nach audit.on_event: Audit-Eintrag ist bereits geschrieben
        raise RuntimeError("Fehler nach dem Audit-Eintrag")

    before = await _counts(pg_core)
    pg_core.bus.subscribe(fails_after_audit)
    async with _client(pg_core) as api:
        assert (await api.post("/api/v1/advisory-sessions", json=SESSION)).status_code == 500
        assert await _counts(pg_core) == before  # weder Sitzung noch SESSION_STARTED committet
        assert (await api.get("/api/v1/audit/verify")).json()["valid"]


async def test_parallel_duplicates_execute_once_on_postgres(pg_core):
    headers = {"Idempotency-Key": "pg-test:task-1:0"}
    async with _client(pg_core) as api:
        a, b = await asyncio.gather(*(api.post("/api/v1/advisory-sessions", json=SESSION, headers=headers)
                                      for _ in range(2)))
        assert a.status_code == b.status_code == 201 and a.json() == b.json()
        assert sorted(r.headers.get("idempotent-replayed", "") for r in (a, b)) == ["", "true"]
        events = (await api.get("/api/v1/audit/events", params={"session_id": a.json()["id"]})).json()
        assert [e["body"]["event_type"] for e in events] == ["SESSION_STARTED"]


async def test_stored_response_survives_process_restart(pg_core):
    headers = {"Idempotency-Key": "pg-test:task-2:0"}
    async with _client(pg_core) as api:
        first = await api.post("/api/v1/advisory-sessions", json=SESSION, headers=headers)
    other_process = await _container()  # neuer Pool, gleiche Datenbank – wie ein zweiter Core-Prozess
    try:
        async with _client(other_process) as api:
            replay = await api.post("/api/v1/advisory-sessions", json=SESSION, headers=headers)
        assert replay.json() == first.json() and replay.headers["idempotent-replayed"] == "true"
    finally:
        await other_process.close()



async def test_parallel_confirmations_confirm_a_recommendation_once(pg_core):
    """Zwei gleichzeitige Bestätigungen (verschiedene Keys, verschiedene Beträge): genau eine gewinnt, die andere 409."""
    from decimal import Decimal

    from golden import run_s2, start_session

    sid = await start_session(pg_core)
    await run_s2(pg_core, sid)
    assessments = await pg_core.suitability.assess(client_id="1024", product_ids=["prd-a", "prd-b", "prd-c", "prd-d"],
                                                   amount_eur=Decimal(50000), session_id=sid)
    rec = await pg_core.recommendations.propose(session_id=sid, client_id="1024",
                                                assessment_ids=[a.id for a in assessments], themes=[])
    await pg_core.recommendations.attach_template(rec.id)
    url = f"/api/v1/recommendations/{rec.id}/confirm"
    bodies = [{"selections": [{"product_id": "prd-a", "amount_eur": amount}]} for amount in (30000, 20000)]
    async with _client(pg_core) as api:
        responses = await asyncio.gather(*(api.post(url, json=b, headers={"Idempotency-Key": f"pg-confirm:{i}"})
                                           for i, b in enumerate(bodies)))
        assert sorted(r.status_code for r in responses) == [200, 409]
        events = (await api.get("/api/v1/audit/events", params={"session_id": sid})).json()
    assert [e["body"]["event_type"] for e in events].count("RECOMMENDATION_CONFIRMED") == 1


async def test_documentation_reads_postgres_records(pg_core):
    """Beratungsdokumentation aus Postgres: Freigaben (eigene Tabelle) und Audit-Zeilen der Sitzung."""
    from decimal import Decimal

    from golden import start_session

    sid = await start_session(pg_core)
    [single] = await pg_core.suitability.assess(client_id="1024", product_ids=["prd-c"], amount_eur=Decimal(50000),
                                                session_id=sid, purpose="ASSESSMENT")
    await pg_core.suitability.review(single.id, session_id=sid, client_id="1024", advisor_id="B-001")
    async with _client(pg_core) as api:
        r = await api.get(f"/api/v1/advisory-sessions/{sid}/documentation")
    assert r.status_code == 200 and "Prüfergebnis bestätigt am" in r.text and "Technologie-ETF C" in r.text
    assert "Hash-Kette intakt" in r.text and "SUITABILITY_REVIEWED" in r.text
