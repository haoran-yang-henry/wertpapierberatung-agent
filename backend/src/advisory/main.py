"""Advisory Core – fachlicher Kern (DDD), kennt keine KI-Frameworks.

Start: uvicorn advisory.main:app --port 8000
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import psycopg
from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from psycopg_pool import PoolTimeout

from advisory.audit.api import router as audit_router
from advisory.catalog.api import router as catalog_router
from advisory.config import Settings
from advisory.container import Container, build_container
from advisory.documentation.api import router as documentation_router
from advisory.infrastructure.write_middleware import WriteTransactionMiddleware
from advisory.knowledge.api import router as knowledge_router
from advisory.profiling.api import router as profiling_router
from advisory.recommendation.api import router as recommendation_router
from advisory.sessions.api import router as sessions_router
from advisory.shared.kernel import DomainError
from advisory.suitability.api import router as suitability_router

API = "/api/v1"


def problem(status: int, title: str, detail: str, code: str, instance: str, **ext: object) -> JSONResponse:
    body = {"type": f"https://advisory.example/problems/{code}", "title": title, "status": status,
            "detail": detail, "instance": instance, **ext}
    return JSONResponse(jsonable_encoder(body), status_code=status, media_type="application/problem+json")


def create_app(settings: Settings | None = None, container: Container | None = None) -> FastAPI:
    settings = settings or (container.settings if container else Settings())

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if getattr(app.state, "container", None) is None:
            app.state.container = await build_container(settings)
        yield
        if container is None:
            await app.state.container.close()

    app = FastAPI(title="Advisory Core", version="0.1.0", lifespan=lifespan,
                  description="Fachlicher Kern der KI-Wertpapierberatung: F01 Kundenanalyse, F02 Geeignetheit, "
                              "F03 Empfehlung, Audit. Domain-Driven Design, keine KI-Abhängigkeiten.",
                  openapi_url=f"{API}/openapi.json")
    app.state.container = container
    app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_methods=["*"], allow_headers=["*"])
    # Schreibende Requests: eine Transaktion je Request, Idempotency-Key = genau einmal wirksam (Spec ADR-12)
    app.add_middleware(WriteTransactionMiddleware, prefix=API, exclude=(f"{API}/dev/",))

    @app.middleware("http")
    async def request_id(request: Request, call_next):  # type: ignore[no-untyped-def]
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex
        response = await call_next(request)
        response.headers["x-request-id"] = rid
        return response

    @app.exception_handler(DomainError)
    async def domain_error(request: Request, exc: DomainError) -> JSONResponse:
        return problem(exc.status, exc.title, exc.detail, exc.code, request.url.path, **exc.extensions)

    @app.exception_handler(PoolTimeout)
    @app.exception_handler(psycopg.OperationalError)
    async def database_unavailable(request: Request, exc: Exception) -> JSONResponse:
        return problem(503, "Datenbank nicht verfügbar", "Bitte versuchen Sie es erneut", "database-unavailable", request.url.path)

    for r in (catalog_router, profiling_router, suitability_router, recommendation_router, sessions_router,
              audit_router, knowledge_router, documentation_router):
        app.include_router(r, prefix=API)

    @app.get("/health", tags=["Ops"])
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/ready", tags=["Ops"])
    async def ready(request: Request) -> dict[str, object]:
        c: Container = request.app.state.container
        if c.pool is not None:
            async with c.pool.connection(timeout=2) as conn:
                await conn.execute("SELECT 1")
        return {"status": "ready", "storage": c.settings.core_storage, "ruleset": c.suitability.ruleset.version,
                "ruleset_checksum": c.suitability.ruleset.checksum, "as_of": c.clock.today().isoformat()}

    @app.get(f"{API}/system/info", tags=["Ops"])
    async def system_info(request: Request) -> dict[str, object]:
        """Datenquellen, Suchverfahren und Regelwerk für die Architekturansicht – Metadaten, keine Kundendaten."""
        c: Container = request.app.state.container
        rs = c.suitability.ruleset
        return {"storage": c.settings.core_storage, "as_of": c.clock.today().isoformat(),
                "ruleset": {"id": rs.id, "version": rs.version, "checksum": rs.checksum},
                "retrieval": c.knowledge.status(), "sources": c.sources()}

    @app.post(f"{API}/dev/reset", tags=["Ops"])
    async def reset(request: Request) -> dict[str, str]:
        """Nur APP_ENV=dev/test: Demo-Daten zurücksetzen (inkl. Audit-Kette). In prod immer 403."""
        c: Container = request.app.state.container
        if c.settings.app_env not in ("dev", "test"):
            return problem(403, "Verboten", "Nur in Entwicklungs- und Testumgebung", "forbidden", request.url.path)  # type: ignore[return-value]
        await c.reset()
        return {"status": "reset"}

    return app


app = create_app()
