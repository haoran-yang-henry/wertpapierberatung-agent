"""MCP-Server gegen den echten Advisory Core in-process (Memory-Storage, ASGI-Transport) – kein Netz, kein LLM."""

from __future__ import annotations

import json
import uuid
from datetime import date

import httpx
import pytest
from mcp import Client

from advisory.config import Settings as CoreSettings
from advisory.container import build_container
from advisory.main import create_app as create_core_app
from advisory_mcp.server import SESSION_META, create_server


@pytest.fixture
async def core():
    container = await build_container(CoreSettings(core_storage="memory", as_of_date=date(2026, 12, 8), app_env="test"))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=create_core_app(container=container)),
                                 base_url="http://core/api/v1") as http:
        yield http


async def write(core: httpx.AsyncClient, method: str, path: str, body: dict) -> dict:
    response = await core.request(method, path, json=body, headers={"Idempotency-Key": str(uuid.uuid4())})
    assert response.status_code < 300, response.text
    return response.json()


async def call(client: Client, tool: str, session_id: str | None, **args: str) -> dict:
    result = await client.call_tool(tool, args, meta={SESSION_META: session_id} if session_id else None)
    text = "".join(c.text for c in result.content if c.type == "text")
    return {"error": text} if result.is_error else json.loads(text)


async def test_only_read_only_tools_are_offered(core):
    async with Client(create_server(core)) as client:
        tools = (await client.list_tools()).tools
    assert {t.name for t in tools} == {"get_profile_summary", "get_assessment", "get_recommendation", "get_rules",
                                       "search_regulations", "search_products"}
    assert all(t.annotations.read_only_hint and not t.annotations.destructive_hint for t in tools)
    assert all("ctx" not in t.input_schema.get("properties", {}) for t in tools)  # Sitzung nie als Modellparameter


async def test_tools_need_a_session_from_the_agent(core):
    async with Client(create_server(core)) as client:
        assert "Keine Beratungssitzung" in (await call(client, "get_profile_summary", None))["error"]


async def test_session_bound_results_follow_the_current_profile(core):
    session = await write(core, "POST", "/advisory-sessions", {"client_id": "1024", "advisor_id": "B-001",
                                                                "planned_amount_eur": 50000})
    sid = session["id"]
    async with Client(create_server(core)) as client:
        profile = await call(client, "get_profile_summary", sid)
        assert profile["version"] == 3 and profile["validation"]["status"] in {"VALID", "VALID_WITH_WARNINGS"}
        assert "remarks" not in profile  # Datenminimierung: nur prüfrelevante Felder
        assert "keine Empfehlung" in (await call(client, "get_recommendation", sid))["error"]

        assessments = await write(core, "POST", "/suitability/assessments",
                                  {"client_id": "1024", "product_ids": ["prd-a", "prd-c"], "amount_eur": 50000,
                                   "session_id": sid})
        await write(core, "POST", "/recommendations", {"session_id": sid, "client_id": "1024",
                                                        "assessment_ids": [a["id"] for a in assessments], "themes": []})
        rec = await call(client, "get_recommendation", sid)
        assert rec["profile_version"] == 3 and rec["candidates"][0]["product_name"] == "Nachhaltigkeitsfonds A"
        etf = await call(client, "get_assessment", sid, product_ref="ETF C")
        assert etf["status"] == "nicht geeignet" and any(c["rule_id"] == "R-01" and c["outcome"] == "FAIL"
                                                         for c in etf["criteria"])

        await write(core, "PATCH", "/clients/1024/profile", {"session_id": sid, "base_version": 3, "horizon_years": 8})
        stale = (await call(client, "get_recommendation", sid))["error"]
        assert "aktuelle Profil (v4)" in stale and "Profil v3" in stale
        missing = (await call(client, "get_assessment", sid, product_ref="ETF C"))["error"]
        assert "keine Prüfung zum aktuellen Profil (v4)" in missing


async def test_rules_and_regulations_carry_ids_and_locators(core):
    session = await write(core, "POST", "/advisory-sessions", {"client_id": "1024", "advisor_id": "B-001"})
    async with Client(create_server(core)) as client:
        rules = await call(client, "get_rules", session["id"])
        assert {"R-01", "R-05", "R-03P"} <= {r["rule_id"] for r in rules["rules"]}
        hits = await call(client, "search_regulations", session["id"], query="Zielmarkt Kenntnisstufe")
        assert hits and all({"source", "locator", "text"} <= set(h) for h in hits)
