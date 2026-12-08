"""Gesprächsverlauf je Sitzung: die SSE-Ereignisse jedes Laufs in Entstehungsreihenfolge (ohne Token).

Warum Ereignisse statt nur der Chat-Nachrichten im Checkpoint: Eine Beratung besteht nicht nur aus Text, sondern aus
Ergebniskarten (Matrix, Empfehlung, Begründung), Guard-Blockaden, Bestätigungen und dem Pfad durch den Graphen. Die UI
baut eine Sitzung nach Neuladen oder Sitzungswechsel deshalb mit denselben Handlern wie live auf – in derselben
Reihenfolge, inklusive des LangGraph-Pfads je Turn. Die Abgrenzung:

* Checkpoint (LangGraph): Arbeitszustand des Graphen – Fortsetzen, Unterbrechen, Kontext für das LLM.
* Audit-Kette (Core): regulatorischer Nachweis, unveränderlich.
* Verlauf (hier): Darstellung für den Berater. Ein Schreibfehler hier stoppt nie einen Lauf.
"""

from __future__ import annotations

import json
import logging
from collections import defaultdict
from datetime import UTC, datetime
from typing import Any, Protocol

log = logging.getLogger(__name__)

TRANSIENT = {"token"}  # Token-Deltas: die fertige Antwort kommt ohnehin als result


class TranscriptStore(Protocol):
    async def setup(self) -> None: ...
    async def append(self, session_id: str, run_id: str, event: str, data: dict[str, Any]) -> None: ...
    async def runs(self, session_id: str) -> list[dict[str, Any]]: ...
    async def summaries(self, session_ids: list[str]) -> dict[str, dict[str, Any]]: ...


def group_runs(rows: list[tuple[str, str, dict[str, Any]]]) -> list[dict[str, Any]]:
    """(run_id, event, data) in Einfügereihenfolge → Läufe mit ihren Ereignissen."""
    runs: dict[str, dict[str, Any]] = {}
    for run_id, event, data in rows:
        runs.setdefault(run_id, {"run_id": run_id, "events": []})["events"].append({"event": event, "data": data})
    return list(runs.values())


def summarize(rows: list[tuple[str, dict[str, Any], datetime]]) -> dict[str, Any]:
    """Kurzfassung einer Sitzung für den Sitzungsverlauf: Titel, Turns, Anliegen, letzter Stand."""
    turns, intents, title, status, last = 0, [], None, None, None
    for event, data, at in rows:
        last = at
        if event == "run_started" and not (data.get("resume") or data.get("recover") or data.get("reattach")):
            turns += 1
            given = data.get("input") or {}
            if title is None and (given.get("attachment") or given.get("message")):
                title = "Gesprächsnotiz (F01)" if given.get("attachment") else given["message"]
        elif event == "plan" and data.get("intent"):
            intents.append(data["intent"])
        elif event == "run_completed":
            status = data.get("status")
    return {"turns": turns, "title": title, "intents": intents, "last_status": status,
            "last_activity_at": last.isoformat() if last else None}


class MemoryTranscript:
    def __init__(self) -> None:
        self._rows: list[tuple[str, str, str, dict[str, Any], datetime]] = []

    async def setup(self) -> None:
        return None

    async def append(self, session_id: str, run_id: str, event: str, data: dict[str, Any]) -> None:
        self._rows.append((session_id, run_id, event, json.loads(json.dumps(data, default=str)), datetime.now(UTC)))

    async def runs(self, session_id: str) -> list[dict[str, Any]]:
        return group_runs([(run_id, event, data) for sid, run_id, event, data, _ in self._rows if sid == session_id])

    async def summaries(self, session_ids: list[str]) -> dict[str, dict[str, Any]]:
        by_session: dict[str, list[tuple[str, dict[str, Any], datetime]]] = defaultdict(list)
        for sid, _, event, data, at in self._rows:
            if sid in session_ids:
                by_session[sid].append((event, data, at))
        return {sid: summarize(rows) for sid, rows in by_session.items()}


class PgTranscript:
    """Tabelle ``agent.transcript`` im Schema des Checkpointers (gleicher Pool, search_path=agent)."""

    SUMMARY_EVENTS = ("run_started", "plan", "run_completed")

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def setup(self) -> None:
        async with self._pool.connection() as conn:
            await conn.execute(
                "CREATE TABLE IF NOT EXISTS transcript (id bigserial PRIMARY KEY, session_id text NOT NULL, "
                "run_id text NOT NULL, event text NOT NULL, data jsonb NOT NULL, "
                "created_at timestamptz NOT NULL DEFAULT now())")
            await conn.execute("CREATE INDEX IF NOT EXISTS transcript_session ON transcript (session_id, id)")

    async def append(self, session_id: str, run_id: str, event: str, data: dict[str, Any]) -> None:
        from psycopg.types.json import Jsonb

        async with self._pool.connection() as conn:
            await conn.execute("INSERT INTO transcript (session_id, run_id, event, data) VALUES (%s, %s, %s, %s)",
                               (session_id, run_id, event, Jsonb(json.loads(json.dumps(data, default=str)))))

    async def runs(self, session_id: str) -> list[dict[str, Any]]:
        async with self._pool.connection() as conn:
            cur = await conn.execute("SELECT run_id, event, data FROM transcript WHERE session_id = %s ORDER BY id",
                                     (session_id,))
            return group_runs([(r["run_id"], r["event"], r["data"]) for r in await cur.fetchall()])

    async def summaries(self, session_ids: list[str]) -> dict[str, dict[str, Any]]:
        if not session_ids:
            return {}
        async with self._pool.connection() as conn:
            cur = await conn.execute(
                "SELECT session_id, event, data, created_at FROM transcript "
                "WHERE session_id = ANY(%s) AND event = ANY(%s) ORDER BY id",
                (session_ids, list(self.SUMMARY_EVENTS)))
            by_session: dict[str, list[tuple[str, dict[str, Any], datetime]]] = defaultdict(list)
            for r in await cur.fetchall():
                by_session[r["session_id"]].append((r["event"], r["data"], r["created_at"]))
        return {sid: summarize(rows) for sid, rows in by_session.items()}


async def record(store: TranscriptStore, session_id: str, run_id: str, event: str, data: Any) -> None:
    """Ein Ereignis festhalten; Fehler nur protokollieren – der Verlauf darf keinen Lauf abbrechen."""
    if event in TRANSIENT or not isinstance(data, dict):
        return
    try:
        await store.append(session_id, run_id, event, data)
    except Exception:  # noqa: BLE001
        log.warning("Verlauf konnte Ereignis %s von %s nicht speichern", event, run_id, exc_info=True)
