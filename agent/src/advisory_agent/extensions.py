"""Capability Interface: MCP-Server, Skills und Plugins – Registry für das „+“-Menü im Chat.

Drei Erweiterungspunkte mit festem Format. Angezeigt wird alles, ausgeführt nur, was freigegeben ist:

- MCP-Server (``extensions.json``): Tool-Quellen über Streamable HTTP, nur lesend. Aktiv ist „advisory-core“, sein
  Status kommt live aus ``tools/list``. Weitere Server sind eingetragen und werden erst nach Freigabe angebunden.
- Skills: eingebaut sind die versionierten KI-Aufgaben (Prompt, Modell, Ausgabeformat, Guard). Weitere Skills im
  Agent-Skills-Format (Ordner mit ``SKILL.md``, Frontmatter ``name`` und ``description``) unter ``skills/`` werden
  erkannt, laufen aber erst nach Freigabe und Aufnahme in ein Release.
- Plugins (``extensions.json``): Pakete aus MCP-Servern und Skills mit Manifest.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from advisory_agent.graph.state import AgentContext
from advisory_agent.mcp_tools import root_cause

HERE = Path(__file__).parent
CORE_SERVER = "advisory-core"
GOVERNANCE = ("Neue MCP-Server, Skills und Plugins nur nach Freigabe durch Fachbereich, IT und Compliance: "
              "Allowlist im Release, MCP-Server nur lesend.")
Status = Literal["active", "prepared", "planned", "off"]
log = logging.getLogger(__name__)


class McpServer(BaseModel):
    id: str
    name: str
    description: str
    access: Literal["read"] = "read"  # Schreibzugriffe laufen nie über MCP, sondern über die Fachschritte im Graphen
    status: Status = "planned"


class Plugin(BaseModel):
    id: str
    name: str
    version: str
    description: str
    mcp_servers: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    status: Status = "planned"


class Registry(BaseModel):
    mcp_servers: list[McpServer]
    plugins: list[Plugin]


def load_registry(path: Path = HERE / "extensions.json") -> Registry:
    return Registry.model_validate_json(path.read_text(encoding="utf-8"))


def _frontmatter(text: str) -> dict[str, str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}
    meta: dict[str, str] = {}
    for line in lines[1:]:
        if line.strip() == "---":
            return meta
        key, sep, value = line.partition(":")
        if sep:
            meta[key.strip()] = value.strip()
    return {}


def skill_folders(root: Path = HERE / "skills") -> list[dict[str, str]]:
    """Skills im Agent-Skills-Format. Gelesen wird nur das Frontmatter: erkannt heißt nicht ausgeführt."""
    found = []
    for path in sorted(root.glob("*/SKILL.md")):
        meta = _frontmatter(path.read_text(encoding="utf-8"))
        if meta.get("name") and meta.get("description"):
            found.append({"id": meta["name"], "description": meta["description"]})
    return found


async def extensions_view(ctx: AgentContext, builtin_skills: list[dict[str, Any]]) -> dict[str, Any]:
    """Inhalt des „+“-Menüs: Live-Status des MCP-Servers, Skills mit Version und Modell, Plugins."""
    registry = load_registry()
    try:
        tools = await ctx.mcp.catalog() if ctx.mcp else None
    except Exception as e:  # noqa: BLE001 – Menü bleibt nutzbar, der Status zeigt den Ausfall
        log.warning("MCP-Server nicht erreichbar: %s", type(root_cause(e)).__name__)
        tools = None
    servers = []
    for server in registry.mcp_servers:
        entry = server.model_dump()
        if server.id == CORE_SERVER:
            entry |= {"status": "active" if tools is not None else "off",
                      "endpoint": ctx.mcp.target if ctx.mcp else None, "tools": [t["name"] for t in tools or []]}
        servers.append(entry)
    skills = [{"id": s["prompt"], "name": s["purpose"], "description": s["output"], "model": s["model"],
               "status": "active" if ctx.llm.online else "off", "source": "eingebaut"} for s in builtin_skills]
    skills += [{**s, "name": s["id"], "model": None, "status": "prepared", "source": "skills/"} for s in skill_folders()]
    return {"mcp_servers": servers, "skills": skills, "plugins": [p.model_dump() for p in registry.plugins],
            "governance": GOVERNANCE}
