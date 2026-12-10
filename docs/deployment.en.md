# Deployment

[Deutsche Version](deployment.md)

The backend runs as a single Cloud Run service; the interface is a static site on GitHub Pages.

```mermaid
flowchart LR
  Pages["GitHub Pages<br/>interface (static)"] -->|REST + SSE · access code| Agent
  subgraph Run["Cloud Run · one container, one instance"]
    Agent["Agent Service :8080<br/>API + interface"] --> Core["Advisory Core :8000"]
    Agent --> MCP["MCP server :8200"] --> Core
  end
  Agent -->|Messages API| LLM["Claude (Anthropic API)"]
  Agent -.->|traces| LF["Langfuse (optional)"]
  SM[("Secret Manager<br/>API key, access code,<br/>Langfuse key")] -.-> Run
```

- Core, MCP server and agent service run in one container (`Dockerfile`, `scripts/cloudrun-start.sh`). Core and MCP
  server listen on localhost only; the agent service serves the API and the interface.
- Data lives in memory, and at most one instance runs. After a restart (a new deployment, or about 15 minutes without
  requests) the demo returns to its initial state. Persistent data would need Cloud SQL (Postgres with pgvector) and
  `CORE_STORAGE`/`AGENT_CHECKPOINTER=postgres`.
- Every request under `/agent/` needs the `X-Access-Code` header. The interface asks for the code once and remembers it
  in the browser. Only the interface, `/health` and `/agent/config` are reachable without the code.
- `static/config.js` holds the agent service URL; empty means same origin. `scripts/build-pages.sh` builds the GitHub
  Pages site from it, and the agent allows that origin through CORS (`CORS_ORIGINS`).

## Backend on Cloud Run

Requirements: a GCP project with billing enabled, gcloud, Docker, and a `.env` with `ANTHROPIC_API_KEY`.
`YOUR_PROJECT_ID` stands for the ID of your GCP project.

```bash
gcloud auth login
PROJECT=YOUR_PROJECT_ID scripts/deploy-gcp.sh
```

The script builds the image, creates missing resources and deploys to europe-west1; run it again for every new
version. Instead of `PROJECT=`, you can set `GCP_PROJECT` in `.env`. Without either, the script uses the gcloud default
project.

It creates only what is missing:

- the Artifact Registry repository `advisory`,
- the service account `advisory-prototype-run`, which can read only these secrets,
- the secret `advisory-prototype-anthropic-api-key` with the key from `.env`,
- the secret `advisory-prototype-access-code` with a random access code that the script prints once, on the first run,
- the secret `advisory-prototype-langfuse-secret-key` with the secret key from `.env`, if Langfuse is set up (see
  below).

To change the access code, store it as a new version of the secret and run the script again:

```bash
printf '%s' 'NEW_CODE' | gcloud secrets versions add advisory-prototype-access-code --data-file=- \
  --project YOUR_PROJECT_ID
```

### Monitoring with Langfuse

If `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` are in `.env`, the Cloud Run instance also sends traces to Langfuse:
one trace per advisor turn (a message or a confirmation), grouped by advisory session. The script takes
`LANGFUSE_BASE_URL` from `.env` and sets the environment to `cloudrun`, so you can tell these traces apart from local
runs in Langfuse. `TRACING_ENVIRONMENT=NAME` sets a different name. If either key is missing, tracing stays off.

- A **Langfuse-Trace** link then appears under every answer. Every visitor sees it; only members of the Langfuse project
  can open it.
- Traces contain conversation content and profile data. IBANs, email addresses and phone numbers are removed first.
- To change the secret key, store it as a new version of `advisory-prototype-langfuse-secret-key`, as with the access
  code, and run the script again.

## Interface on GitHub Pages

Once:

1. In the repository settings under **Pages**, choose **GitHub Actions** as the source. On GitHub Free this works only
   for public repositories.
2. Set the agent service URL as a repository variable. The script prints the matching command at the end:
   `gh variable set AGENT_API_URL --body "AGENT_URL"`.
3. Run `gh workflow run pages.yml`.

After that, every push to `main` that changes the interface rebuilds the site. It is served at
`https://OWNER.github.io/REPO/`; the Cloud Run URL serves the same interface.

## Costs

No instance runs without requests. Costs come from instance runtime and model calls. A spend limit in the Anthropic
Console caps the model costs.

## Try it locally

Start the container without model calls:

```bash
docker build -t advisory-prototype .
docker run --rm -p 8080:8080 -e LLM_OFFLINE=true -e ACCESS_CODE=test \
  -e 'CORS_ORIGINS=["http://localhost:8081"]' advisory-prototype
```

In a second terminal, build and serve the Pages version:

```bash
scripts/build-pages.sh /tmp/pages http://localhost:8080
python3 -m http.server 8081 --directory /tmp/pages
```

Then open <http://localhost:8081> and enter the access code `test`.
