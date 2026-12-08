import { defineConfig } from "@playwright/test";

const core = "http://127.0.0.1:18800";
const agent = "http://127.0.0.1:18810";
const python = process.env.E2E_PYTHON_COMMAND || "uv run";
const postgres = process.env.E2E_DATABASE_URL;
const env = {
  APP_ENV: "test",
  AS_OF_DATE: "2026-12-08",
  CORE_STORAGE: postgres ? "postgres" : "memory",
  AGENT_CHECKPOINTER: postgres ? "postgres" : "memory",
  DATABASE_URL: postgres || "",
  CORE_URL: core,
  LLM_OFFLINE: "true",
  EMBEDDINGS_URL: "",
  ANTHROPIC_API_KEY: "",
  LANGFUSE_PUBLIC_KEY: "",
  LANGFUSE_SECRET_KEY: "",
};

export default defineConfig({
  testDir: "./e2e",
  // Alle Specs teilen einen Core (Kunde 1024): parallel würden sich Profiländerungen (V1) gegenseitig stören.
  workers: 1,
  fullyParallel: false,
  use: { baseURL: agent, viewport: { width: 1440, height: 1000 } },
  webServer: [
    { command: `${python} uvicorn advisory.main:app --port 18800`, url: `${core}/ready`, env },
    { command: `${python} uvicorn advisory_agent.main:app --port 18810`, url: `${agent}/health`, env },
    // Agent mit Fehlerinjektion für die Durability-Tests (Stream-Abbruch, verlorene Core-Antwort, langsamer Lauf)
    { command: `${python} uvicorn fault_agent:app --app-dir e2e --port 18820`, url: "http://127.0.0.1:18820/health", env },
  ],
});
