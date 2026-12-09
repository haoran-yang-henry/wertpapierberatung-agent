"""Startpunkt: ``uvicorn advisory_mcp.main:app --port 8200`` (Streamable HTTP unter ``/mcp``)."""

from __future__ import annotations

import os

from advisory_mcp.server import create_server

server = create_server(core_url=os.environ.get("CORE_URL", "http://localhost:8000"))
# Zustandslos: Jeder Aufruf trägt seine Sitzung in _meta, der Server hält keine Verbindungszustände.
app = server.streamable_http_app(stateless_http=True, json_response=True)
