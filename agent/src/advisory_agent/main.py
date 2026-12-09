"""Agent Service: LangGraph-Orchestrierung, SSE-API und Berater-UI. Spricht mit dem Core nur über REST.

Start: uvicorn advisory_agent.main:app --port 8100
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterable, AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

import psycopg
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.sse import EventSourceResponse, ServerSentEvent
from fastapi.staticfiles import StaticFiles
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from pydantic import BaseModel, Field

from advisory_agent import tracing
from advisory_agent.access import AccessCodeMiddleware
from advisory_agent.config import AgentSettings, load_settings
from advisory_agent.core_client import CoreClient, CoreError
from advisory_agent.graph.build import build_graph, routing_functions
from advisory_agent.graph.state import AgentContext
from advisory_agent.graph.topology import graph_view
from advisory_agent.guards import MAX_CHAT, MAX_NOTE, mask_trace
from advisory_agent.i18n import Lang, negotiate
from advisory_agent.llm import TASKS, LLMGateway
from advisory_agent.mcp_tools import McpToolbox
from advisory_agent.runner import AgentRunner
from advisory_agent.runs import MemorySessionLock, PgSessionLock, Run, RunManager, SessionBusy
from advisory_agent.extensions import extensions_view
from advisory_agent.system import API_VERSION, skill_catalog, system_view
from advisory_agent.transcript import MemoryTranscript, PgTranscript

STATIC = Path(__file__).parent / "static"
logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")


def get_runner(request: Request) -> AgentRunner:
    return request.app.state.runner


Runner = Annotated[AgentRunner, Depends(get_runner)]


def get_runs(request: Request) -> RunManager:
    return request.app.state.runs


Runs = Annotated[RunManager, Depends(get_runs)]


def request_lang(accept_language: Annotated[str | None, Header()] = None) -> Lang:
    """Sprache der Oberfläche (``Accept-Language: de|en``); ohne Angabe Deutsch."""
    return negotiate(accept_language)


RequestLang = Annotated[Lang, Depends(request_lang)]

# Ablehnungen des Agenten (HTTPException) auf Englisch; Problem-Antworten des Core bleiben unverändert (deutsch).
HTTP_EN = {
    "Gesprächsnotiz muss Text enthalten": "The conversation note must contain text",
    "Nachricht oder Gesprächsnotiz überschreitet die zulässige Länge":
        "The message or conversation note exceeds the permitted length",
    "Bitte zuerst die offene Bestätigung abschließen": "Please complete the open confirmation first",
    "Der letzte Lauf wurde unterbrochen – bitte zuerst fortsetzen": "The last run was interrupted – please resume it first",
    "Keine offene Bestätigung in dieser Sitzung": "There is no open confirmation in this session",
    "Diese Bestätigung ist nicht mehr offen": "This confirmation is no longer open",
    "Ungültige Entscheidung für diese Bestätigung": "Invalid decision for this confirmation",
    "In dieser Sitzung läuft bereits eine Anfrage": "A request is already running in this session",
    "Kein unterbrochener Lauf in dieser Sitzung": "There is no interrupted run in this session",
    "Lauf in diesem Prozess nicht bekannt – bitte den Sitzungsstand neu laden":
        "Run not known in this process – please reload the session state",
    "Bitte zuerst den offenen Lauf abschließen oder eine neue Sitzung öffnen":
        "Please finish the open run first or open a new session",
    "Datensatz wurde in dieser Sitzung nicht gefunden": "Record not found in this session",
}


class SessionIn(BaseModel):
    client_id: str = "1024"
    planned_amount_eur: float | None = 50000


class AmountIn(BaseModel):
    planned_amount_eur: float | None = Field(gt=0)  # null = Betrag noch offen (R-03 → Prüfung erforderlich)


class MessageIn(BaseModel):
    text: str = ""
    attachment: dict[str, Any] | None = None


async def message_payload(session_id: str, body: MessageIn, r: Runner, lang: Lang = "de") -> dict[str, Any]:
    note = (body.attachment or {}).get("text")
    if note is not None and not isinstance(note, str):
        raise HTTPException(422, "Gesprächsnotiz muss Text enthalten")
    if len(body.text) > MAX_CHAT or len(note or "") > MAX_NOTE:
        raise HTTPException(413, "Nachricht oder Gesprächsnotiz überschreitet die zulässige Länge")
    payload = await r.message_input(session_id, body.text, body.attachment, lang)
    snapshot = await r.snapshot(session_id)
    if snapshot["interrupts"]:
        raise HTTPException(409, "Bitte zuerst die offene Bestätigung abschließen")
    if snapshot["next"]:  # unter der Sitzungssperre geprüft: offene Knoten ohne interrupt = abgebrochener Lauf
        # Neue Eingaben würden die offenen Knoten verwerfen – ein bereits im Core committeter Schritt (z. B. die
        # Bestätigung) wäre dann im Agent-Zustand nie angekommen. Deshalb zuerst fortsetzen.
        raise HTTPException(409, "Der letzte Lauf wurde unterbrochen – bitte zuerst fortsetzen")
    values = snapshot["values"]
    prior_route = values.get("router") or {}
    if "focused_products" not in values and prior_route.get("intent") == "QUESTION":
        payload["focused_products"] = prior_route.get("product_ids") or []
    return payload


async def resume_payload(session_id: str, body: dict[str, Any], r: Runner, lang: Lang = "de") -> Command:
    await r.ctx.core.session(session_id)
    interrupts = (await r.snapshot(session_id))["interrupts"]
    if not interrupts:
        raise HTTPException(409, "Keine offene Bestätigung in dieser Sitzung")
    interrupt_id = body.get("interrupt_id", interrupts[0]["interrupt_id"])
    pending = next((item for item in interrupts if item["interrupt_id"] == interrupt_id), None)
    if pending is None:
        raise HTTPException(409, "Diese Bestätigung ist nicht mehr offen")
    allowed = {"APPROVE", "CANCEL"} if pending["kind"] in ("confirm_profile", "confirm_assessment") else {"APPROVE", "EDIT", "REJECT"}
    if body.get("decision") not in allowed:
        raise HTTPException(422, "Ungültige Entscheidung für diese Bestätigung")
    decision = mask_trace(data={key: value for key, value in body.items() if key != "interrupt_id"})
    # Die Fortsetzung antwortet in der aktuellen Sprache der Oberfläche, auch wenn der Turn in der anderen begann.
    return Command(resume={interrupt_id: decision}, update={"lang": lang})


# Läufe starten in Dependencies: Sperre und Vorbedingungen werden geprüft, bevor der SSE-Stream beginnt (409/422
# als normale Problem-Antwort). Der Lauf selbst läuft danach unabhängig von der Verbindung (runs.py).


async def _start(runs: RunManager, session_id: str, prepare: Any, kind: str) -> Run:
    try:
        return await runs.start(session_id, prepare, kind=kind)
    except SessionBusy:
        raise HTTPException(409, "In dieser Sitzung läuft bereits eine Anfrage") from None


async def start_message_run(session_id: str, body: MessageIn, r: Runner, runs: Runs, lang: RequestLang) -> Run:
    return await _start(runs, session_id, lambda: message_payload(session_id, body, r, lang), "message")


async def start_resume_run(session_id: str, body: dict[str, Any], r: Runner, runs: Runs, lang: RequestLang) -> Run:
    return await _start(runs, session_id, lambda: resume_payload(session_id, body, r, lang), "resume")


async def start_recover_run(session_id: str, r: Runner, runs: Runs) -> Run:
    async def prepare() -> None:
        await r.ctx.core.session(session_id)
        snapshot = await r.snapshot(session_id)
        if snapshot["interrupts"] or not snapshot["next"]:
            raise HTTPException(409, "Kein unterbrochener Lauf in dieser Sitzung")
        return None  # Eingabe None: LangGraph setzt am letzten Checkpoint fort

    return await _start(runs, session_id, prepare, "recover")


def existing_run(session_id: str, run_id: str, runs: Runs) -> Run:
    run = runs.get(session_id, run_id)
    if run is None:
        raise HTTPException(404, "Lauf in diesem Prozess nicht bekannt – bitte den Sitzungsstand neu laden")
    return run


async def _postgres_checkpointer(settings: AgentSettings) -> tuple[Any, Any]:
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg.rows import dict_row
    from psycopg_pool import AsyncConnectionPool

    async with await psycopg.AsyncConnection.connect(settings.database_url, autocommit=True) as conn:
        await conn.execute("CREATE SCHEMA IF NOT EXISTS agent")
    sep = "&" if "?" in settings.database_url else "?"
    pool = AsyncConnectionPool(f"{settings.database_url}{sep}options=-csearch_path%3Dagent", open=False,
                               kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row})
    await pool.open(wait=True, timeout=15)
    saver = AsyncPostgresSaver(pool)  # type: ignore[arg-type]
    await saver.setup()
    return saver, pool


def create_app(settings: AgentSettings | None = None, *, core: CoreClient | None = None,
               checkpointer: Any = None, mcp: McpToolbox | None = None) -> FastAPI:
    settings = settings or load_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        pool = None
        if getattr(app.state, "runner", None) is None:
            saver = checkpointer
            if saver is None:
                saver, pool = (await _postgres_checkpointer(settings) if settings.agent_checkpointer == "postgres"
                               else (InMemorySaver(), None))
            app.state.runner = make_runner(settings, core or CoreClient(settings.core_url), saver, mcp)
            lock = PgSessionLock(settings.database_url) if pool is not None else MemorySessionLock()
            transcript = PgTranscript(pool) if pool is not None else MemoryTranscript()
            await transcript.setup()
            app.state.runs = RunManager(app.state.runner.run, lock, transcript)
        if tracing.init(settings, hidden_spans=routing_functions(app.state.runner.graph)):
            asyncio.get_running_loop().run_in_executor(None, tracing.prefetch_project)  # Trace-Link ohne Wartezeit
        yield
        await app.state.runs.shutdown()
        await asyncio.to_thread(tracing.shutdown)  # nach den Läufen: Puffer leeren
        await app.state.runner.ctx.core.close()
        if pool is not None:
            await pool.close()

    app = FastAPI(title="Advisory Agent", version="0.1.0", lifespan=lifespan,
                  description="LangGraph-Orchestrierung, SSE und Berater-UI. Fachlogik liegt im Advisory Core.")
    app.state.runner = make_runner(settings, core, checkpointer, mcp) if (core and checkpointer) else None
    app.state.runs = RunManager(app.state.runner.run, MemorySessionLock()) if app.state.runner else None
    # Öffentliches Deployment: Zugangscode für /agent/*; CORS als äußerste Schicht, damit auch die 401-Antwort für die
    # Oberfläche auf GitHub Pages lesbar ist. Content-Disposition freigeben: Dateiname der Beratungsdokumentation.
    if settings.access_required:
        app.add_middleware(AccessCodeMiddleware, code=settings.access_code.get_secret_value())  # type: ignore[union-attr]
    if settings.cors_origins:
        app.add_middleware(CORSMiddleware, allow_origins=settings.cors_origins, allow_methods=["*"],
                           allow_headers=["*"], expose_headers=["Content-Disposition"], max_age=600)

    @app.exception_handler(CoreError)
    async def core_error(request: Request, exc: CoreError) -> JSONResponse:
        return JSONResponse(exc.problem, status_code=exc.status, media_type="application/problem+json")

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> JSONResponse:
        english = negotiate(request.headers.get("accept-language")) == "en"
        title = "Agent request rejected" if english else "Agent-Anfrage abgelehnt"
        detail = HTTP_EN.get(exc.detail, exc.detail) if english and isinstance(exc.detail, str) else exc.detail
        return JSONResponse({"type": "about:blank", "title": title, "status": exc.status_code,
                             "detail": detail, "instance": request.url.path}, status_code=exc.status_code,
                            headers=exc.headers, media_type="application/problem+json")

    @app.get("/agent/config")
    async def config(r: Runner) -> dict[str, Any]:
        return {"api": API_VERSION, "access": "code" if settings.access_required else "open",
                "llm_online": r.ctx.llm.online, "langfuse_enabled": settings.langfuse_enabled,
                "langfuse_url": settings.langfuse_base_url if settings.langfuse_enabled else None,
                "checkpointer": type(r.graph.checkpointer).__name__, "core_url": settings.core_url,
                "advisor_id": settings.advisor_id,
                "models": {k: {"model": v.model, "effort": v.effort, "prompt": v.prompt} for k, v in TASKS.items()}}

    @app.get("/agent/system")
    async def system(r: Runner, lang: RequestLang) -> dict[str, Any]:
        """Architekturansicht (Folie 7) mit Live-Status, Lese-Tools im MCP-Format und LLM-Aufgaben."""
        return await system_view(settings, r.ctx, r.graph, lang)

    @app.get("/agent/extensions")
    async def extensions(r: Runner, lang: RequestLang) -> dict[str, Any]:
        """Capability Interface für das „+“-Menü: MCP-Server (live), Skills, Plugins – mit Freigabestatus."""
        return await extensions_view(r.ctx, skill_catalog(lang), lang)

    @app.get("/agent/profile/options")
    async def profile_options(r: Runner) -> dict[str, list[str]]:
        return await r.ctx.core.profile_options()

    @app.get("/agent/graph")
    async def graph(r: Runner, lang: RequestLang) -> dict[str, Any]:
        """Topologie des kompilierten Graphen mit Fachzuordnung (Cockpit-Ansicht) und Mermaid-Quelltext."""
        return {**graph_view(r.graph, lang), "mermaid": r.graph.get_graph().draw_mermaid()}

    @app.get("/agent/clients")
    async def clients(r: Runner) -> list[dict[str, Any]]:
        return await r.ctx.core.clients()

    @app.get("/agent/clients/{client_id}/sessions")
    async def client_sessions(client_id: str, r: Runner, runs: Runs) -> list[dict[str, Any]]:
        """Sitzungsverlauf eines Kunden: Core-Sitzungen (neueste zuerst) mit Kurzfassung aus dem Gesprächsverlauf."""
        sessions = await r.ctx.core.sessions_for_client(client_id)
        summaries = await runs.transcript.summaries([s["id"] for s in sessions])
        empty = {"turns": 0, "title": None, "intents": [], "last_status": None, "last_activity_at": None}
        return [{**s, **summaries.get(s["id"], empty)} for s in sessions]

    @app.get("/agent/sessions/{session_id}/transcript")
    async def transcript(session_id: str, r: Runner, runs: Runs) -> list[dict[str, Any]]:
        """Alle Läufe der Sitzung mit ihren Ereignissen in Entstehungsreihenfolge (ohne Token-Deltas)."""
        await r.ctx.core.session(session_id)
        return await runs.transcript.runs(session_id)

    @app.post("/agent/sessions", status_code=201)
    async def start_session(body: SessionIn, r: Runner) -> dict[str, Any]:
        session = await r.ctx.core.start_session(body.client_id, settings.advisor_id, body.planned_amount_eur)
        view = await r.ctx.core.profile(body.client_id, session_id=session["id"])
        return {"session": session, **view}

    @app.get("/agent/sessions/{session_id}")
    async def get_session(session_id: str, r: Runner, runs: Runs, include_results: bool = False) -> dict[str, Any]:
        session = await r.ctx.core.session(session_id)
        view = await r.ctx.core.profile(session["client_id"])
        snapshot = await r.snapshot(session_id)
        run = runs.latest(session_id)
        # Offene Knoten ohne interrupt und ohne laufenden Lauf: abgebrochen (Neustart, Core-Ausfall) → fortsetzbar
        stalled = bool(snapshot["next"]) and not snapshot["interrupts"] and not (run and not run.done)
        recoverable = stalled and not await runs.lock.is_locked(session_id)
        result = {"session": session, **view, **snapshot, "run": run.view() if run else None,
                  "recoverable": recoverable}
        if include_results:
            result["results"] = await r.session_results(session_id, snapshot["values"], view["profile"]["version"])
        return result

    @app.post("/agent/sessions/{session_id}/messages", response_class=EventSourceResponse)
    async def post_message(run: Annotated[Run, Depends(start_message_run)]) -> AsyncIterable[ServerSentEvent]:
        async for ev in run.follow():  # Verbindungsabbruch beendet nur das Folgen, nicht den Lauf
            yield ev

    @app.post("/agent/sessions/{session_id}/resume", response_class=EventSourceResponse)
    async def resume(run: Annotated[Run, Depends(start_resume_run)]) -> AsyncIterable[ServerSentEvent]:
        async for ev in run.follow():
            yield ev

    @app.post("/agent/sessions/{session_id}/recover", response_class=EventSourceResponse)
    async def recover(run: Annotated[Run, Depends(start_recover_run)]) -> AsyncIterable[ServerSentEvent]:
        """Abgebrochenen Lauf ab dem letzten Checkpoint fortsetzen (Core-Aufrufe sind idempotent)."""
        async for ev in run.follow():
            yield ev

    @app.get("/agent/sessions/{session_id}/runs/{run_id}/events", response_class=EventSourceResponse)
    async def run_events(run: Annotated[Run, Depends(existing_run)], after: int | None = None,
                         last_event_id: Annotated[str | None, Header()] = None) -> AsyncIterable[ServerSentEvent]:
        """Wieder anhängen: Ereignisse nach ``after`` bzw. ``Last-Event-ID``, danach live bis zum Laufende."""
        start = after if after is not None else int(last_event_id) if (last_event_id or "").isdigit() else 0
        async for ev in run.follow(start):
            yield ev

    @app.get("/agent/sessions/{session_id}/events")
    async def session_events(session_id: str, r: Runner) -> list[dict[str, Any]]:
        await r.ctx.core.session(session_id)
        return await r.ctx.core.audit_events(session_id)

    @app.get("/agent/sessions/{session_id}/profile/conflicts")
    async def profile_conflicts(session_id: str, r: Runner) -> list[dict[str, Any]]:
        session = await r.ctx.core.session(session_id)
        return await r.ctx.core.profile_conflicts(session["client_id"])

    @asynccontextmanager
    async def idle_session(session_id: str, r: AgentRunner, runs: RunManager) -> AsyncIterator[dict[str, Any]]:
        """Profil und Anlagebetrag nur ändern, wenn kein Lauf aktiv oder offen ist: Der Graph liest beides je Turn neu."""
        try:
            lease = await runs.acquire(session_id)
        except SessionBusy:
            raise HTTPException(409, "In dieser Sitzung läuft bereits eine Anfrage") from None
        try:
            session = await r.ctx.core.session(session_id)
            if (await r.snapshot(session_id))["next"]:
                raise HTTPException(409, "Bitte zuerst den offenen Lauf abschließen oder eine neue Sitzung öffnen")
            yield session
        finally:
            await lease.release()

    @app.patch("/agent/sessions/{session_id}/profile")
    async def edit_profile(session_id: str, body: dict[str, Any], r: Runner, runs: Runs) -> dict[str, Any]:
        async with idle_session(session_id, r, runs) as session:
            return await r.ctx.core.edit_profile(session["client_id"], session_id, mask_trace(data=body))

    @app.patch("/agent/sessions/{session_id}")
    async def set_planned_amount(session_id: str, body: AmountIn, r: Runner, runs: Runs) -> dict[str, Any]:
        """Anlagebetrag dieser Beratung (im Cockpit im Profilbereich). Keine neue Profilversion; Prüfungen und
        Empfehlungen zum alten Betrag werden beim nächsten Auftrag neu erstellt."""
        async with idle_session(session_id, r, runs):
            return {"session": await r.ctx.core.set_planned_amount(session_id, body.planned_amount_eur)}

    @app.get("/agent/sessions/{session_id}/records/{kind}/{record_id}")
    async def session_record(session_id: str, kind: str, record_id: str, r: Runner) -> dict[str, Any]:
        core = r.ctx.core
        session = await core.session(session_id)
        if kind == "profile":
            client_id = session["client_id"]
            profile = next((p for p in await core.profile_versions(client_id)
                            if f"{client_id}:v{p['version']}" == record_id), None)
            if profile is not None:
                return profile
        else:
            load = {"assessment": core.assessment, "recommendation": core.recommendation, "extraction": core.extraction}.get(kind)
            if load is not None:
                record = await load(record_id)
                if record["session_id"] == session_id and record["client_id"] == session["client_id"]:
                    return record
        raise HTTPException(404, "Datensatz wurde in dieser Sitzung nicht gefunden")

    @app.get("/agent/sessions/{session_id}/documentation")
    async def documentation(session_id: str, r: Runner) -> Response:
        """Beratungsdokumentation zum Herunterladen: HTML aus dem Documentation Service des Core (deutsch,
        druckfertig). Der Agent reicht sie unverändert durch."""
        doc = await r.ctx.core.documentation(session_id)
        disposition = doc.headers.get("content-disposition") or 'attachment; filename="Beratungsdokumentation.html"'
        return Response(doc.content, media_type="text/html; charset=utf-8",
                        headers={"Content-Disposition": disposition, "Cache-Control": "no-store"})

    @app.get("/agent/audit")
    async def audit(r: Runner, session_id: str) -> dict[str, Any]:
        await r.ctx.core.session(session_id)
        return {"events": await r.ctx.core.audit_events(session_id), "verify": await r.ctx.core.audit_verify()}

    @app.post("/agent/dev/reset")
    async def reset(r: Runner) -> dict[str, Any]:
        return await r.ctx.core.dev_reset()

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/agent/access")
    async def access() -> dict[str, bool]:
        """Prüft den Zugangscode (AccessCodeMiddleware); ohne konfigurierten Code immer erfolgreich."""
        return {"ok": True}

    @app.get("/")
    async def index() -> FileResponse:
        return FileResponse(STATIC / "index.html")

    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app


def make_runner(settings: AgentSettings, core: CoreClient | None, checkpointer: Any,
                mcp: McpToolbox | None = None) -> AgentRunner:
    """``mcp``: Tool-Server des Q&A-Agenten; Standard ist ``settings.mcp_url`` (Streamable HTTP)."""
    ctx = AgentContext(core=core or CoreClient(settings.core_url), llm=LLMGateway(settings), advisor_id=settings.advisor_id,
                       mcp=mcp or McpToolbox(settings.mcp_url))
    return AgentRunner(build_graph(checkpointer), ctx, settings)


app = create_app()
