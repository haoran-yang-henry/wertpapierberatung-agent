#!/usr/bin/env bash
# Startet Advisory Core (:8000), MCP-Server advisory-core (:8200) und Agent Service (:8100); Strg+C beendet alle.
set -euo pipefail
cd "$(dirname "$0")/.."
docker compose -f infra/docker-compose.yml up -d --wait
uv run uvicorn advisory.main:app --port 8000 --reload --reload-dir backend/src &
CORE=$!
uv run uvicorn advisory_mcp.main:app --port 8200 --reload --reload-dir mcp-server/src &
MCP=$!
trap 'kill $CORE $MCP 2>/dev/null' EXIT
for _ in $(seq 1 40); do curl -sf localhost:8000/health >/dev/null && break; sleep 0.25; done
for _ in $(seq 1 40); do curl -sf localhost:8200/health >/dev/null && break; sleep 0.25; done
echo "Advisory Core und MCP-Server laufen – starte Agent Service: http://localhost:8100"
uv run uvicorn advisory_agent.main:app --port 8100 --reload --reload-dir agent/src
