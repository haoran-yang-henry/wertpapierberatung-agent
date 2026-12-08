#!/usr/bin/env bash
# Startet Advisory Core (:8000) und Agent Service (:8100) gemeinsam; Strg+C beendet beide.
set -euo pipefail
cd "$(dirname "$0")/.."
docker compose -f infra/docker-compose.yml up -d --wait
uv run uvicorn advisory.main:app --port 8000 --reload --reload-dir backend/src &
CORE=$!
trap 'kill $CORE 2>/dev/null' EXIT
for _ in $(seq 1 40); do curl -sf localhost:8000/health >/dev/null && break; sleep 0.25; done
echo "Advisory Core läuft – starte Agent Service: http://localhost:8100"
uv run uvicorn advisory_agent.main:app --port 8100 --reload --reload-dir agent/src
