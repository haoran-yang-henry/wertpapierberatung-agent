.PHONY: db-up db-down migrate core mcp agent agent-faults dev test test-pg e2e test-e2e ingest audit-verify lint-imports check reset graph

db-up:        ## Postgres starten
	docker compose -f infra/docker-compose.yml up -d --wait

db-down:
	docker compose -f infra/docker-compose.yml down

migrate:
	uv run alembic upgrade head

core:         ## Advisory Core (DDD, REST) auf :8000
	uv run uvicorn advisory.main:app --port 8000 --reload --reload-dir backend/src

mcp:          ## MCP-Server advisory-core (Lese-Tools über die Core-API) auf :8200
	uv run uvicorn advisory_mcp.main:app --port 8200 --reload --reload-dir mcp-server/src

agent:        ## Agent Service (LangGraph, SSE, UI) auf :8100
	uv run uvicorn advisory_agent.main:app --port 8100 --reload --reload-dir agent/src

agent-faults: ## Agent mit Fehlerinjektion auf :8120 (Resilienz-Demo, Spec ADR-12/§13.6); Core muss laufen
	uv run uvicorn fault_agent:app --app-dir e2e --port 8120

dev:          ## Core + MCP-Server + Agent zusammen
	./scripts/dev.sh

test:
	uv run pytest -q

test-e2e: e2e

e2e:
	npm run test:e2e

ingest:
	uv run advisor-ingest --source backend/src/advisory/data/documents

audit-verify:
	curl --fail --silent --show-error http://localhost:8000/api/v1/audit/verify

lint-imports: ## Architekturregeln prüfen (Entkopplung, Domänenreinheit)
	uv run lint-imports

check: test lint-imports

test-pg:      ## Tests inkl. Postgres-Integration (Transaktionen, Idempotenz, Sitzungssperre); vorher make db-up
	TEST_DATABASE_URL=$${TEST_DATABASE_URL:-postgresql://advisor:advisor@localhost:5432/advisor_test} uv run pytest -q

reset:        ## Demo-Daten zurücksetzen
	curl -s -X POST localhost:8000/api/v1/dev/reset && echo

graph:        ## kompilierten LangGraph als Mermaid ausgeben
	uv run python -m advisory_agent.graph.export
