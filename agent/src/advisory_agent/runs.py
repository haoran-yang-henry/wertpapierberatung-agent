"""Läufe sind vom HTTP-Stream entkoppelt (Durable Execution im Prototyp, Spec ADR-12).

* Ein Lauf läuft als Hintergrund-Task bis zum Ende oder bis zum nächsten ``interrupt`` – auch wenn der Browser die
  Verbindung verliert. Ereignisse werden mit fortlaufender ID gepuffert; der Client hängt sich mit ``Last-Event-ID``
  bzw. ``after`` wieder an.
* Pro Sitzung höchstens ein Lauf: Sperre im Prozess (Tests, In-Memory) oder prozessübergreifend über ein
  Postgres-Advisory-Lock auf eigener Verbindung – stirbt der Prozess, gibt Postgres die Sperre frei.
* Bricht ein Prozess mitten im Lauf ab, bleibt der letzte Checkpoint; ``recover`` setzt dort fort. Core-Aufrufe tragen
  Idempotency-Keys aus thread_id und LangGraph-Task-ID – ein wiederholter Knoten schreibt nichts doppelt.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

import psycopg
from fastapi.sse import ServerSentEvent

from advisory_agent.transcript import MemoryTranscript, TranscriptStore, record

log = logging.getLogger(__name__)


class SessionBusy(Exception):
    """In dieser Sitzung läuft bereits ein Lauf (in diesem oder einem anderen Prozess)."""


class Lease(Protocol):
    async def release(self) -> None: ...


class SessionLock(Protocol):
    async def acquire(self, session_id: str) -> Lease: ...
    async def is_locked(self, session_id: str) -> bool: ...


# =========================================================================== Sperren


class MemorySessionLock:
    def __init__(self) -> None:
        self._held: set[str] = set()

    async def acquire(self, session_id: str) -> Lease:
        if session_id in self._held:
            raise SessionBusy(session_id)
        self._held.add(session_id)
        return _MemoryLease(self._held, session_id)

    async def is_locked(self, session_id: str) -> bool:
        return session_id in self._held


@dataclass
class _MemoryLease:
    held: set[str]
    session_id: str

    async def release(self) -> None:
        self.held.discard(self.session_id)


class PgSessionLock:
    """``pg_try_advisory_lock`` auf Sitzungsebene: gilt für alle Agent-Prozesse an derselben Datenbank."""

    NAMESPACE = 7302

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    async def acquire(self, session_id: str) -> Lease:
        conn = await psycopg.AsyncConnection.connect(self._dsn, autocommit=True)
        try:
            cur = await conn.execute("SELECT pg_try_advisory_lock(%s, hashtext(%s))", (self.NAMESPACE, session_id))
            acquired = (await cur.fetchone())[0]
        except BaseException:
            await conn.close()
            raise
        if not acquired:
            await conn.close()
            raise SessionBusy(session_id)
        return _PgLease(conn, session_id)

    async def is_locked(self, session_id: str) -> bool:
        """Nur lesen (pg_locks) – ein Statusabruf darf nie einen gleichzeitigen Laufstart verdrängen."""
        async with await psycopg.AsyncConnection.connect(self._dsn, autocommit=True) as conn:
            cur = await conn.execute(
                "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND classid = %s::oid "
                "AND objid = (hashtext(%s)::bigint & 4294967295)::oid AND objsubid = 2 AND granted "
                "AND database = (SELECT oid FROM pg_database WHERE datname = current_database()))",
                (self.NAMESPACE, session_id))
            return bool((await cur.fetchone())[0])


@dataclass
class _PgLease:
    conn: psycopg.AsyncConnection[Any]
    session_id: str

    async def release(self) -> None:
        try:
            await self.conn.execute("SELECT pg_advisory_unlock(%s, hashtext(%s))", (PgSessionLock.NAMESPACE,
                                                                                    self.session_id))
        finally:
            await self.conn.close()  # schließt auch bei Fehler – Postgres gibt die Sperre dann selbst frei


# =========================================================================== Läufe

# Nach diesen Ereignissen arbeitet der Graph nicht mehr (pausiert oder beendet); es folgen nur noch Audit, Protokoll
# und die Freigabe der Sperre. Clients dürfen darauf sofort reagieren, z. B. „Bestätigen“ direkt nach dem Interrupt.
SETTLING = frozenset({"interrupt", "error", "run_completed"})


@dataclass
class Run:
    id: str
    session_id: str
    kind: str  # message | resume | recover
    events: list[ServerSentEvent] = field(default_factory=list)
    status: str | None = None
    settling: bool = False
    done: bool = False
    _changed: asyncio.Condition = field(default_factory=asyncio.Condition, repr=False)

    async def push(self, ev: ServerSentEvent) -> None:
        async with self._changed:
            self.events.append(ServerSentEvent(id=str(len(self.events) + 1), event=ev.event, data=ev.data))
            if ev.event == "run_completed":
                self.status = ev.data["status"]
            self.settling = self.settling or ev.event in SETTLING
            self._changed.notify_all()

    async def finish(self) -> None:
        async with self._changed:
            self.done = True
            self._changed.notify_all()

    async def wait_done(self) -> None:
        async with self._changed:
            await self._changed.wait_for(lambda: self.done)

    async def follow(self, after: int = 0) -> AsyncIterator[ServerSentEvent]:
        """Gepufferte Ereignisse ab ``after`` und danach live bis zum Laufende. Abbruch beendet nur das Folgen."""
        seen = max(0, after)
        while True:
            async with self._changed:
                await self._changed.wait_for(lambda n=seen: len(self.events) > n or self.done)
                batch, done = self.events[seen:], self.done
            for ev in batch:
                yield ev
            seen += len(batch)
            if done and seen >= len(self.events):
                return

    def view(self) -> dict[str, Any]:
        return {"run_id": self.id, "kind": self.kind, "active": not self.done, "status": self.status,
                "events": len(self.events)}


Driver = Callable[[str, Any, str], AsyncIterator[ServerSentEvent]]


class RunManager:
    def __init__(self, drive: Driver, lock: SessionLock, transcript: TranscriptStore | None = None,
                 settle_timeout: float = 10.0) -> None:
        self._drive, self.lock = drive, lock
        self.transcript: TranscriptStore = transcript or MemoryTranscript()
        self._latest: dict[str, Run] = {}  # letzter Lauf je Sitzung in diesem Prozess
        self._tasks: set[asyncio.Task[None]] = set()
        self._settle_timeout = settle_timeout

    async def acquire(self, session_id: str) -> Lease:
        """Sperre der Sitzung. Hat der laufende Lauf schon ``interrupt``, ``error`` oder ``run_completed`` gemeldet,
        fehlen nur noch Audit, Protokoll und Freigabe: dann auf sein Ende warten statt ``SessionBusy`` (vorher: 409,
        wenn der Berater direkt nach dem Interrupt bestätigte). Läuft der Graph noch, bleibt es bei ``SessionBusy``.
        Gilt nur für Läufe dieses Prozesses; einen Lauf in einem anderen Prozess sieht nur die Postgres-Sperre."""
        try:
            return await self.lock.acquire(session_id)
        except SessionBusy:
            run = self._latest.get(session_id)
            if run is None or run.done or not run.settling:
                raise
        try:
            await asyncio.wait_for(run.wait_done(), self._settle_timeout)
        except TimeoutError:
            raise SessionBusy(session_id) from None
        return await self.lock.acquire(session_id)

    def latest(self, session_id: str) -> Run | None:
        return self._latest.get(session_id)

    def get(self, session_id: str, run_id: str) -> Run | None:
        run = self._latest.get(session_id)
        return run if run is not None and run.id == run_id else None

    async def start(self, session_id: str, prepare: Callable[[], Awaitable[Any]], *, kind: str) -> Run:
        """Sperre nehmen, Vorbedingungen unter der Sperre prüfen (check-then-act), Lauf im Hintergrund starten."""
        lease = await self.acquire(session_id)
        try:
            payload = await prepare()
        except BaseException:
            await lease.release()
            raise
        run = Run(id=f"run-{uuid.uuid4().hex[:8]}", session_id=session_id, kind=kind)
        self._latest[session_id] = run
        task = asyncio.create_task(self._execute(run, payload, lease), name=f"agent-{run.id}")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return run

    async def _execute(self, run: Run, payload: Any, lease: Lease) -> None:
        try:
            async for ev in self._drive(run.session_id, payload, run.id):
                await run.push(ev)
                await record(self.transcript, run.session_id, run.id, ev.event, ev.data)
        except asyncio.CancelledError:
            log.warning("Lauf %s beim Herunterfahren abgebrochen – Fortsetzen ab letztem Checkpoint möglich", run.id)
            raise
        except Exception:  # noqa: BLE001 – der Runner meldet Fehler selbst; hier nur das Sicherheitsnetz
            log.exception("Lauf %s unerwartet beendet", run.id)
        finally:
            # Erst die Sitzung freigeben, dann das Ende melden: Wer das Stream-Ende sieht, darf sofort weiterschreiben.
            # (Umgekehrt bekäme der nächste Request ein 409, solange die Postgres-Freigabe noch läuft.)
            try:
                await lease.release()
            finally:
                await run.finish()

    async def shutdown(self, grace_seconds: float = 10) -> None:
        """Laufende Läufe zu Ende kommen lassen; danach abbrechen (der Checkpoint bleibt erhalten)."""
        tasks = list(self._tasks)
        if not tasks:
            return
        _, pending = await asyncio.wait(tasks, timeout=grace_seconds)
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)

    async def wait_idle(self) -> None:
        """Für Tests: bis alle Läufe dieses Prozesses beendet sind."""
        while self._tasks:
            # asyncio.wait gibt die Schleife frei, damit die Done-Callbacks (discard) laufen. gather endet bei schon
            # fertigen Tasks sofort, ohne abzugeben – dann leert sich _tasks nie (Endlosschleife).
            await asyncio.wait(list(self._tasks))
