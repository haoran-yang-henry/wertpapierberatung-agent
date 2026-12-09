# KI-Wertpapierberatung

[Deutsche Version](README.md)

Prototype of an advisor cockpit for securities advisory. An AI agent (LangGraph, Claude) supports the advisor with
client analysis, the suitability assessment and the recommendation; whether a product is suitable is computed by a
versioned rule set.

Clients, products and rule set are synthetic. The prototype is not investment advice and not a production system.

## Demo

Live: <https://haoran-yang-henry.github.io/wertpapierberatung-agent/> (access code on request). The live version keeps
its data in memory and returns to its initial state after about 15 minutes without requests. How it runs on Cloud Run
and GitHub Pages is described in [docs/deployment.en.md](docs/deployment.en.md).

The interface starts in German; switch to English with **EN** at the top right. A walkthrough with client 1024
(profile v3, validated, investment amount €50,000):

1. In the **+** menu, choose **Attach conversation note**, then **Load sample note** and **Analyse note**. The agent
   lists the changes with supporting quotes. The investment horizon conflicts with the existing profile and the
   advisor decides; after that, profile v4 applies.
2. Ask "Which products fit?". Of four products, Nachhaltigkeitsfonds A (sustainability fund, fit 0.805) and
   Mischfonds B (mixed fund, 0.530) are suitable, Technologie-ETF C (technology ETF) is not (R-01, R-07), and
   Anleihefonds D (bond fund) needs a manual review (R-05). The rationale follows below.
3. Ask "Why is Technologie-ETF C not suitable?". The answer cites rule IDs and legal references.
4. Choose **Record selection …** and confirm the amounts. The Core then checks the selection again with the actual
   amounts and the portfolio rule R-03P.
5. The **Audit** tab lists the session's events and shows whether the hash chain is intact. **Documentation**
   downloads the session's advisory record (in German).

Client 2048 shows the negative case: its profile is older than 24 months (V-02). The suitability check and the
recommendation stay locked until the advisor has updated the profile with the client.

## Run locally

Requirements: Python 3.12 or newer with [uv](https://docs.astral.sh/uv/), Docker for PostgreSQL, and Node.js 22, which
only the end-to-end tests need.

```bash
cp .env.example .env   # add ANTHROPIC_API_KEY; without a key the agent runs offline with templates
uv sync
make dev               # PostgreSQL (Docker), Core :8000, MCP server :8200, agent :8100
```

Then open <http://localhost:8100>. `make reset` restores the demo data.

Without Docker: set `CORE_STORAGE=memory` and `AGENT_CHECKPOINTER=memory` in `.env` and run `make core`, `make mcp` and
`make agent`, each in its own terminal. The data then lives in memory only.

Claude Haiku handles routing; Claude Sonnet handles extraction, the rationale and follow-up questions. The prompts are
versioned (`agent/src/advisory_agent/prompts/`, mapping in `llm.py`).

## Features

- **Client analysis (F01):** The agent reads profile fields from a conversation note and backs each one with a
  verbatim quote. The Core compares them with the existing profile; where values differ, the advisor decides. After
  validation (V-01 to V-04) a new profile version is created.
- **Suitability (F02):** Rules R-01 to R-07 check every product deterministically and cite their legal basis, for
  example Art. 54 of Delegated Regulation (EU) 2017/565 (DelVO). A single product can also be checked on its own; the
  advisor approves the result.
- **Recommendation (F03):** Only suitable products are recommended, ranked by a fit score that leaves commissions out.
  The model writes the rationale as a labelled draft, which five guards (G-01 to G-05) check. If no model is available
  or the draft still fails the guards on the second attempt, the rationale comes from a template. After the selection,
  the Core checks again with the actual amounts and the portfolio rule R-03P.
- **Follow-up questions:** A Q&A agent with read-only access through MCP answers questions such as "Why not …?". A
  citation guard checks the rule IDs and legal references it names.
- **Advisory record:** **Documentation** downloads the session as an HTML file with the profile, the checks and their
  legal references, the recommendation and rationale, the approvals and the audit trail. The browser can print it to
  PDF.
- **Transparency:** Tabs show the progress per step, the LangGraph path per turn, the architecture with live status and
  the audit trail. Traces can optionally go to Langfuse.
- **Language:** The interface and the agent's replies are available in German and English (**DE**/**EN** at the top
  right). Domain documents stay in German.

## Architecture

```mermaid
flowchart LR
  UI["Advisor cockpit<br/>(browser)"] -->|REST + SSE| Agent["Agent Service :8100<br/>LangGraph · FastAPI"]
  Agent -->|REST| Core["Advisory Core :8000<br/>FastAPI · DDD · rule set · audit"]
  Agent -->|MCP, read-only| MCP["MCP server advisory-core :8200"]
  MCP -->|REST| Core
  Agent -->|Messages API| LLM["Claude (Anthropic API)"]
  Agent -.->|traces| LF["Langfuse (optional)"]
  Core --> PG[("PostgreSQL")]
  Agent -->|checkpoints| PG
```

- The Core computes suitability, ranking and the portfolio check with the versioned rule set and stores the rule set's
  checksum with every check. Without a model, the agent routes by keywords and the texts come from templates.
- The model has no write access. The Q&A agent uses only the MCP server's read tools; the agent writes profile
  changes, the selection and check results only after the advisor approves them (`interrupt()`).
- Every domain event is stored in a SHA-256 hash chain. Idempotency keys make each write take effect exactly once,
  even when a run is interrupted and resumed.
- The agent talks to the Core only over REST, and the Core knows no AI frameworks. `import-linter` enforces four such
  contracts.

```text
backend/     Advisory Core (DDD): profiling (F01), suitability (F02), recommendation (F03), documentation,
             audit, knowledge, sessions; rule set and demo data in src/advisory/data
mcp-server/  MCP server "advisory-core" with six read tools over the Core's REST API
agent/       Agent service: LangGraph graph, prompts, guards, SSE API and the cockpit (static/)
e2e/         Playwright tests and an agent with fault injection for the durability tests
infra/       docker-compose for PostgreSQL with pgvector
scripts/     local start (dev.sh), container start, deployment (deploy-gcp.sh), build for GitHub Pages
```

With the Core running, its API docs are at <http://localhost:8000/docs>. The advisory record is also available directly
via `GET /api/v1/advisory-sessions/{id}/documentation`.

## Tests

```bash
make check     # pytest (Core, agent, MCP server) and import-linter
make test-pg   # adds the Postgres integration tests; run make db-up first
npm ci && npx playwright install chromium
make e2e       # Playwright; starts Core, MCP server and agent itself, in memory and without a model
```

`make e2e` also covers the deployment variant: the interface on its own origin and the agent with access code and
CORS. CI (GitHub Actions) runs `uv sync --locked`, `make check` and `make e2e` against PostgreSQL.

## Limitations

- Data and rule set are synthetic and simplified; there is no transaction or holdings data.
- There is no login and no role model; the advisor is always `B-001`. In the deployment, a single shared access code
  is the only protection.
- The model is called through the Anthropic API. In the target architecture it runs through a gateway in an approved
  environment.
- Vector search needs a configured embedding service (`EMBEDDINGS_URL`); otherwise search is full-text and lexical.
- The advisory record is an HTML export without archiving or electronic signature.
