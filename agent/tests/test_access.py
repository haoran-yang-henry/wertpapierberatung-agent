"""Öffentliches Deployment: Zugangscode für /agent/* und CORS für die Oberfläche auf GitHub Pages."""

from __future__ import annotations

import httpx
from langgraph.checkpoint.memory import InMemorySaver

from advisory_agent.config import AgentSettings
from advisory_agent.main import create_app
from conftest import offline_settings

PAGES = "https://advisor.github.io"
CODE = "demo-Zugang-42"


def client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://agent", timeout=30)


def deployed_app(core_client):
    return create_app(offline_settings(access_code=CODE, cors_origins=[PAGES]), core=core_client,
                      checkpointer=InMemorySaver())


async def test_access_code_protects_the_agent_api_but_not_the_page(core_client):
    async with client(deployed_app(core_client)) as http:
        # offen: Oberfläche, Health und die Konfiguration, die der Oberfläche sagt, dass ein Code nötig ist
        assert (await http.get("/")).status_code == 200
        assert "apiBase" in (await http.get("/static/config.js")).text
        assert (await http.get("/health")).status_code == 200
        assert (await http.get("/agent/config")).json()["access"] == "code"
        # ohne oder mit falschem Code: 401 als problem+json in der Sprache der Oberfläche
        missing = await http.get("/agent/clients")
        assert missing.status_code == 401 and missing.headers["content-type"] == "application/problem+json"
        assert missing.json()["title"] == "Zugangscode erforderlich"
        wrong = await http.get("/agent/clients", headers={"x-access-code": "falsch", "accept-language": "en"})
        assert wrong.status_code == 401 and wrong.json()["title"] == "Access code required"
        # mit Code: Prüfung, API, SSE-Lauf und Download der Beratungsdokumentation
        ok = {"x-access-code": CODE}
        assert (await http.get("/agent/access", headers=ok)).json() == {"ok": True}
        assert [c["client_id"] for c in (await http.get("/agent/clients", headers=ok)).json()] == ["1024", "2048"]
        session = await http.post("/agent/sessions", json={"client_id": "1024", "planned_amount_eur": 50000}, headers=ok)
        sid = session.json()["session"]["id"]
        run = await http.post(f"/agent/sessions/{sid}/messages", json={"text": "Welche Produkte passen?"}, headers=ok)
        assert run.headers["content-type"].startswith("text/event-stream") and "event: run_completed" in run.text
        assert (await http.get(f"/agent/sessions/{sid}/documentation")).status_code == 401
        doc = await http.get(f"/agent/sessions/{sid}/documentation", headers=ok)
        assert doc.status_code == 200 and "Beratungsdokumentation_Kunde-1024" in doc.headers["content-disposition"]


async def test_cors_lets_the_pages_frontend_read_responses(core_client):
    async with client(deployed_app(core_client)) as http:
        preflight = await http.options("/agent/sessions", headers={
            "origin": PAGES, "access-control-request-method": "POST",
            "access-control-request-headers": "content-type,x-access-code,accept-language"})
        assert preflight.status_code == 200 and preflight.headers["access-control-allow-origin"] == PAGES
        assert "x-access-code" in preflight.headers["access-control-allow-headers"].lower()
        # auch die 401 trägt CORS-Header: die Oberfläche zeigt den Zugangsdialog statt eines Netzwerkfehlers
        denied = await http.get("/agent/clients", headers={"origin": PAGES})
        assert denied.status_code == 401 and denied.headers["access-control-allow-origin"] == PAGES
        # Dateiname der Beratungsdokumentation (Content-Disposition) ist für die Oberfläche lesbar
        config = await http.get("/agent/config", headers={"origin": PAGES})
        assert "content-disposition" in config.headers["access-control-expose-headers"].lower()
        foreign = await http.options("/agent/sessions", headers={
            "origin": "https://other.example", "access-control-request-method": "POST"})
        assert foreign.status_code == 400 and "access-control-allow-origin" not in foreign.headers


async def test_local_default_is_open_and_same_origin(core_client):
    app = create_app(offline_settings(), core=core_client, checkpointer=InMemorySaver())
    async with client(app) as http:
        assert (await http.get("/agent/config")).json()["access"] == "open"
        assert (await http.get("/agent/access")).json() == {"ok": True}
        r = await http.get("/agent/clients", headers={"origin": PAGES})
        assert r.status_code == 200 and "access-control-allow-origin" not in r.headers


def test_deployment_settings_come_from_the_environment(monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", f'["{PAGES}"]')
    monkeypatch.setenv("ACCESS_CODE", CODE)
    settings = AgentSettings(_env_file=None)
    assert settings.cors_origins == [PAGES] and settings.access_required
    monkeypatch.setenv("ACCESS_CODE", "")
    assert not AgentSettings(_env_file=None).access_required  # leer = offen (lokale Entwicklung)
