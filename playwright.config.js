import { tmpdir } from "node:os";
import { join } from "node:path";
import { defineConfig } from "@playwright/test";

const core = "http://127.0.0.1:18800";
const agent = "http://127.0.0.1:18810";
const mcp = "http://127.0.0.1:18830";
// Wie im Deployment: Oberfläche auf eigener Herkunft (GitHub Pages), Agent Service mit Zugangscode und CORS
const pages = "http://127.0.0.1:18840";
const protectedAgent = "http://127.0.0.1:18850";
const pagesDir = join(tmpdir(), "advisory-e2e-pages");
const python = process.env.E2E_PYTHON_COMMAND || "uv run";
const postgres = process.env.E2E_DATABASE_URL;
const env = {
  APP_ENV: "test",
  AS_OF_DATE: "2026-12-08",
  CORE_STORAGE: postgres ? "postgres" : "memory",
  AGENT_CHECKPOINTER: postgres ? "postgres" : "memory",
  DATABASE_URL: postgres || "",
  CORE_URL: core,
  MCP_URL: `${mcp}/mcp`,
  LLM_OFFLINE: "true",
  EMBEDDINGS_URL: "",
  ANTHROPIC_API_KEY: "",
  LANGFUSE_PUBLIC_KEY: "",
  LANGFUSE_SECRET_KEY: "",
  ACCESS_CODE: "",
  CORS_ORIGINS: "[]",
};

export default defineConfig({
  testDir: "./e2e",
  // Alle Specs teilen einen Core (Kunde 1024): parallel würden sich Profiländerungen (V1) gegenseitig stören.
  workers: 1,
  fullyParallel: false,
  use: { baseURL: agent, viewport: { width: 1440, height: 1000 } },
  webServer: [
    { command: `${python} uvicorn advisory.main:app --port 18800`, url: `${core}/ready`, env },
    // MCP-Server „advisory-core“: Lese-Tools des Q&A-Agenten über die REST-API des Core
    { command: `${python} uvicorn advisory_mcp.main:app --port 18830`, url: `${mcp}/health`, env },
    { command: `${python} uvicorn advisory_agent.main:app --port 18810`, url: `${agent}/health`, env },
    // Agent mit Fehlerinjektion für die Durability-Tests (Stream-Abbruch, verlorene Core-Antwort, langsamer Lauf)
    { command: `${python} uvicorn fault_agent:app --app-dir e2e --port 18820`, url: "http://127.0.0.1:18820/health", env },
    // Deployment-Variante (e2e/pages_frontend.spec.js): geschützter Agent + mit scripts/build-pages.sh gebaute Seite
    { command: `${python} uvicorn advisory_agent.main:app --port 18850`, url: `${protectedAgent}/health`,
      env: { ...env, ACCESS_CODE: "e2e-zugang", CORS_ORIGINS: JSON.stringify([pages]) } },
    { command: `scripts/build-pages.sh "${pagesDir}" ${protectedAgent} && exec python3 -m http.server 18840 --bind 127.0.0.1 --directory "${pagesDir}"`,
      url: `${pages}/index.html` },
  ],
});
