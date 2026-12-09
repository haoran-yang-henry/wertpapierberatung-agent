"""MCP-Client des Agenten: lesende Tools des MCP-Servers „advisory-core“, gebunden an die Beratungssitzung.

- Das Modell sieht nur Name, Beschreibung und Eingabeschema der Tools (``tools/list``).
- Die Sitzung setzt der Agent bei jedem Aufruf in ``_meta`` – das Modell kann keine fremde Sitzung abfragen.
- Angeboten werden nur Tools mit ``readOnlyHint``: Schreibzugriffe laufen über den deterministischen Ablauf.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from mcp import Client

SESSION_META = "advisory.example/session-id"  # Protokollvertrag mit dem MCP-Server (dort gleichnamige Konstante)


def root_cause(e: BaseException) -> BaseException:
    """Der MCP-Client läuft in anyio-Task-Groups: Fehler kommen als ExceptionGroup – für Log und Anzeige auspacken."""
    while isinstance(e, BaseExceptionGroup) and e.exceptions:
        e = e.exceptions[0]
    return e


def _read_only(tool: Any) -> bool:
    return bool(tool.annotations and tool.annotations.read_only_hint)


class McpSession:
    """Eine MCP-Verbindung für einen Q&A-Turn: freigegebene Tools und Aufrufe mit Sitzungsbindung."""

    def __init__(self, client: Client, tools: list[Any], session_id: str) -> None:
        self._client, self._session_id = client, session_id
        self.tools = [t for t in tools if _read_only(t)]
        self._names = {t.name for t in self.tools}

    def schemas(self) -> list[dict[str, Any]]:
        """Tool-Definitionen für ``bind_tools`` (Anthropic-Format: name, description, input_schema)."""
        return [{"name": t.name, "description": t.description or "", "input_schema": t.input_schema} for t in self.tools]

    async def call(self, name: str, arguments: dict[str, Any]) -> tuple[str, bool]:
        """``(Text, Fehler?)``. Nicht freigegebene Tools werden nicht weitergereicht."""
        if name not in self._names:
            return json.dumps({"error": f"Tool „{name}“ ist nicht freigegeben"}, ensure_ascii=False), True
        result = await self._client.call_tool(name, arguments, meta={SESSION_META: self._session_id})
        text = "".join(c.text for c in result.content if c.type == "text")
        return (json.dumps({"error": text}, ensure_ascii=False), True) if result.is_error else (text, False)


class McpToolbox:
    """``server``: URL (Streamable HTTP) oder – in Tests – eine MCPServer-Instanz (in-process)."""

    def __init__(self, server: Any) -> None:
        self.server = server

    @property
    def target(self) -> str:
        return self.server if isinstance(self.server, str) else "in-process"

    @asynccontextmanager
    async def session(self, session_id: str) -> AsyncIterator[McpSession]:
        async with Client(self.server, read_timeout_seconds=15) as client:
            yield McpSession(client, (await client.list_tools()).tools, session_id)

    async def catalog(self) -> list[dict[str, Any]]:
        """``tools/list`` des Servers im MCP-Format (Architekturansicht)."""
        async with Client(self.server, read_timeout_seconds=5) as client:
            tools = (await client.list_tools()).tools
        return [{"name": t.name, "description": t.description, "inputSchema": t.input_schema,
                 "annotations": {"readOnlyHint": _read_only(t),
                                 "openWorldHint": bool(t.annotations and t.annotations.open_world_hint)}}
                for t in tools]
