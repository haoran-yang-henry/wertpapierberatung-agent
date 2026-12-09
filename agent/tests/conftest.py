"""Integrationstests des Agenten: echter Advisory Core in-process (Memory-Storage) über httpx-ASGITransport,
MCP-Server „advisory-core“ in-process über demselben Core, InMemorySaver als Checkpointer, LLM offline oder als Fake.
Kein Netz, keine Kosten."""

from __future__ import annotations

from datetime import date
from typing import Any

import httpx
import pytest
from langgraph.checkpoint.memory import InMemorySaver

from advisory.config import Settings as CoreSettings
from advisory.container import build_container
from advisory.main import create_app as create_core_app
from advisory_agent.config import AgentSettings
from advisory_agent.core_client import CoreClient
from advisory_agent.main import make_runner
from advisory_agent.mcp_tools import McpToolbox
from advisory_agent.runner import AgentRunner
from advisory_mcp.server import create_server

UNREACHABLE_MCP = "http://127.0.0.1:9/mcp"  # Tests erreichen nie einen lokal laufenden Dev-Server


def offline_settings(**kw: Any) -> AgentSettings:
    return AgentSettings(**{"llm_offline": True, "anthropic_api_key": None, "langfuse_public_key": None,
                            "langfuse_secret_key": None, "mcp_url": UNREACHABLE_MCP,
                            "access_code": None, "cors_origins": [], **kw})  # unabhängig von einer lokalen .env


@pytest.fixture
async def core_container():
    return await build_container(CoreSettings(core_storage="memory", as_of_date=date(2026, 12, 8), app_env="test"))


@pytest.fixture
def core_app(core_container):
    return create_core_app(container=core_container)


@pytest.fixture
async def core_client(core_app):
    client = CoreClient("http://core", transport=httpx.ASGITransport(app=core_app))
    yield client
    await client.close()


@pytest.fixture
async def mcp_toolbox(core_app):
    """MCP-Server in-process; er liest über die REST-API desselben In-Process-Core wie ``core_client``."""
    http = httpx.AsyncClient(transport=httpx.ASGITransport(app=core_app), base_url="http://core/api/v1")
    yield McpToolbox(create_server(http))
    await http.aclose()


@pytest.fixture
def runner(core_client) -> AgentRunner:
    return make_runner(offline_settings(), core_client, InMemorySaver())


async def collect(runner: AgentRunner, session_id: str, payload: Any) -> list[tuple[str, Any]]:
    events = [(ev.event, ev.data) async for ev in runner.run(session_id, payload)]
    errors = [d for e, d in events if e == "error"]
    assert not errors, errors
    planned = next((d["steps"] for e, d in events if e == "plan"), None)
    if planned:  # der angezeigte Plan muss dem tatsächlich gelaufenen Pfad entsprechen
        ran = list(dict.fromkeys(d["node"] for e, d in events if e == "step_started"
                                 and d["node"] not in ("ingest_message", "route_intent")))
        stop = next((e for e, _ in events if e == "interrupt"), None)
        expected = [s["id"] for s in planned]
        if stop:
            ran_set = set(ran)
            expected = expected[:max(i for i, s in enumerate(expected) if s in ran_set) + 1]
        assert ran == expected or _ends_early(ran, expected), (ran, expected)
    return events


def _ends_early(ran: list[str], expected: list[str]) -> bool:
    """Erlaubte Abweichung: fachlicher Abbruch endet früher in respond – Profil gesperrt (erst load_context kennt
    die Gültigkeit), Auswahl ungültig, Guard-Retry. Gelaufene Plan-Schritte müssen in Plan-Reihenfolge liegen."""
    in_plan = [n for n in ran if n in expected]
    ordered = in_plan == [n for n in expected if n in set(in_plan)]
    return ran[-1] == "respond" and ordered and all(n in expected or n == "profile_blocked" for n in ran)


def of(events: list[tuple[str, Any]], name: str) -> list[Any]:
    return [d for e, d in events if e == name]


def result(events: list[tuple[str, Any]], kind: str) -> Any:
    return next(d["payload"] for d in of(events, "result") if d["type"] == kind)
