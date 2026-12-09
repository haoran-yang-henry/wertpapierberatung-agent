# Prototyp als ein Container für Cloud Run: Advisory Core, MCP-Server und Agent Service, Daten im Speicher
# (README → Deployment). Der Agent Service liefert API und Oberfläche auf $PORT; Core und MCP-Server nur auf localhost.
#
#   docker build -t advisory-prototype .
#   docker run --rm -p 8080:8080 -e LLM_OFFLINE=true advisory-prototype   # → http://localhost:8080
FROM python:3.13-slim

COPY --from=ghcr.io/astral-sh/uv:0.12.2 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never PYTHONUNBUFFERED=1
WORKDIR /app

# Abhängigkeiten als eigene Schicht: ändern sich seltener als der Code
COPY pyproject.toml uv.lock ./
COPY backend/pyproject.toml backend/
COPY agent/pyproject.toml agent/
COPY mcp-server/pyproject.toml mcp-server/
RUN uv sync --frozen --no-dev --no-install-workspace

COPY backend backend
COPY agent agent
COPY mcp-server mcp-server
COPY scripts/cloudrun-start.sh scripts/
RUN uv sync --frozen --no-dev

RUN useradd --system --uid 10001 app
USER app
ENV PATH="/app/.venv/bin:$PATH" \
    APP_ENV=prod CORE_STORAGE=memory AGENT_CHECKPOINTER=memory AS_OF_DATE=2026-12-08 \
    CORE_URL=http://127.0.0.1:8000 MCP_URL=http://127.0.0.1:8200/mcp PORT=8080
EXPOSE 8080
CMD ["scripts/cloudrun-start.sh"]
