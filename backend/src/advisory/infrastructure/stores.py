"""Adapter: Postgres (psycopg 3, JSONB) und In-Memory-Implementierungen der Ports."""

from __future__ import annotations

import asyncio
import copy
import json
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import AsyncConnectionPool

from advisory.audit.domain import GENESIS, chain_hash
from advisory.shared.kernel import InvariantViolation, NotFound

_AUDIT_LOCK = 730_201


async def open_pool(dsn: str) -> AsyncConnectionPool:
    pool = AsyncConnectionPool(dsn, min_size=1, max_size=8, open=False, kwargs={"row_factory": dict_row})
    await pool.open(wait=True, timeout=15)
    return pool


async def truncate_all(pool: AsyncConnectionPool) -> None:
    """Nur für die Demo (APP_ENV=dev): TRUNCATE ist vom Append-only-Trigger bewusst nicht erfasst."""
    async with pool.connection() as conn:
        await conn.execute("TRUNCATE advisory.aggregate, advisory.idempotency_key, knowledge.chunk, audit.audit_event "
                           "RESTART IDENTITY")


# =========================================================================== Unit of Work
#
# Ein schreibender Request = eine Datenbanktransaktion: Fachänderung, Audit-Ereignis (Hash-Kette) und gespeicherte
# Idempotenz-Antwort werden gemeinsam committet. Die Stores teilen sich die Verbindung über eine ContextVar; jeder
# Store-Aufruf läuft in einem Savepoint, damit ein abgefangener Fehler (z. B. UniqueViolation → 409) die äußere
# Transaktion nicht unbrauchbar macht.

_TX: ContextVar[psycopg.AsyncConnection[Any] | None] = ContextVar("advisory_tx", default=None)


@asynccontextmanager
async def _conn(pool: AsyncConnectionPool) -> AsyncIterator[psycopg.AsyncConnection[Any]]:
    tx = _TX.get()
    if tx is None:
        async with pool.connection() as conn:
            yield conn
    else:
        async with tx.transaction():  # Savepoint innerhalb der Request-Transaktion
            yield tx


class TxControl:
    """Vom Aufrufer gesetzt: ``rollback_only`` verwirft die gesamte Transaktion beim Verlassen."""

    rollback_only = False


class PgUnitOfWork:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    @asynccontextmanager
    async def __call__(self) -> AsyncIterator[TxControl]:
        control = TxControl()
        if _TX.get() is not None:  # verschachtelt: die äußere Transaktion entscheidet
            yield control
            return
        async with self._pool.connection() as conn, conn.transaction():
            token = _TX.set(conn)
            try:
                yield control
            finally:
                _TX.reset(token)
            if control.rollback_only:
                raise psycopg.Rollback()  # beendet den Block ohne Commit


class MemoryUnitOfWork:
    """In-Memory: keine Rücknahme – reicht für Unit-Tests; Atomarität wird gegen Postgres getestet."""

    @asynccontextmanager
    async def __call__(self) -> AsyncIterator[TxControl]:
        yield TxControl()


# =========================================================================== Idempotency-Keys


@dataclass(frozen=True)
class StoredResponse:
    fingerprint: str
    status_code: int
    body: bytes
    media_type: str


class PgIdempotencyStore:
    """Der INSERT … ON CONFLICT blockiert parallele Duplikate, bis die erste Transaktion committet oder zurückrollt."""

    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def claim(self, key: str, fingerprint: str) -> StoredResponse | None:
        """None = Key ist neu und gehört dieser Transaktion; sonst die gespeicherte Antwort."""
        async with _conn(self._pool) as conn:
            cur = await conn.execute(
                "INSERT INTO advisory.idempotency_key (key, fingerprint, status_code, body, media_type) "
                "VALUES (%s, %s, 0, '', '') ON CONFLICT (key) DO NOTHING RETURNING key", (key, fingerprint))
            if await cur.fetchone():
                return None
            cur = await conn.execute("SELECT fingerprint, status_code, body, media_type FROM advisory.idempotency_key "
                                     "WHERE key = %s", (key,))
            row = await cur.fetchone()
        return StoredResponse(row["fingerprint"], row["status_code"], bytes(row["body"]), row["media_type"])

    async def complete(self, key: str, response: StoredResponse) -> None:
        async with _conn(self._pool) as conn:
            await conn.execute("UPDATE advisory.idempotency_key SET status_code = %s, body = %s, media_type = %s "
                               "WHERE key = %s", (response.status_code, response.body, response.media_type, key))

    async def release(self, key: str) -> None:
        """Postgres: Rollback der Transaktion gibt den Key frei."""


class MemoryIdempotencyStore:
    def __init__(self) -> None:
        self._done: dict[str, StoredResponse] = {}
        self._locks: dict[str, asyncio.Lock] = {}

    async def claim(self, key: str, fingerprint: str) -> StoredResponse | None:
        lock = self._locks.setdefault(key, asyncio.Lock())
        await lock.acquire()  # paralleles Duplikat wartet wie in Postgres auf den ersten Request
        if key in self._done:
            lock.release()
            return self._done[key]
        return None

    async def complete(self, key: str, response: StoredResponse) -> None:
        self._done[key] = response

    async def release(self, key: str) -> None:
        lock = self._locks.get(key)
        if lock is not None and lock.locked():
            lock.release()

    def clear(self) -> None:
        self._done.clear()
        self._locks.clear()


# =========================================================================== DocumentStore


class PgDocumentStore:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def insert(self, kind: str, id: str, doc: dict[str, Any], *, client_id: str | None = None,
                     session_id: str | None = None) -> None:
        try:
            async with _conn(self._pool) as conn:
                await conn.execute(
                    "INSERT INTO advisory.aggregate (kind, id, client_id, session_id, doc) VALUES (%s, %s, %s, %s, %s)",
                    (kind, id, client_id, session_id, Jsonb(doc)))
        except psycopg.errors.UniqueViolation:
            raise InvariantViolation(f"{kind} {id} existiert bereits (parallele Änderung?)") from None

    async def update(self, kind: str, id: str, doc: dict[str, Any], *, expect: dict[str, Any] | None = None) -> None:
        # Mit ``expect`` prüft das UPDATE den Zustand selbst: Eine parallele Transaktion, die zuerst committet,
        # ändert die Zeile – Postgres wertet die Bedingung danach neu aus, die zweite Änderung trifft keine Zeile.
        sql, args = "UPDATE advisory.aggregate SET doc = %s, updated_at = now() WHERE kind = %s AND id = %s", [Jsonb(doc), kind, id]
        if expect:
            sql += " AND doc @> %s"
            args.append(Jsonb(expect))
        async with _conn(self._pool) as conn:
            updated = (await conn.execute(sql, args)).rowcount == 1
        if updated:
            return
        if expect and await self.get(kind, id) is not None:
            raise InvariantViolation(f"{kind} {id} wurde parallel geändert", expected=expect)
        raise NotFound(f"{kind} {id} nicht gefunden")

    async def get(self, kind: str, id: str) -> dict[str, Any] | None:
        async with _conn(self._pool) as conn:
            cur = await conn.execute("SELECT doc FROM advisory.aggregate WHERE kind = %s AND id = %s", (kind, id))
            row = await cur.fetchone()
            return row["doc"] if row else None

    async def find(self, kind: str, *, client_id: str | None = None,
                   session_id: str | None = None) -> list[dict[str, Any]]:
        sql, args = "SELECT doc FROM advisory.aggregate WHERE kind = %s", [kind]
        if client_id is not None:
            sql += " AND client_id = %s"
            args.append(client_id)
        if session_id is not None:
            sql += " AND session_id = %s"
            args.append(session_id)
        async with _conn(self._pool) as conn:
            cur = await conn.execute(sql + " ORDER BY seq", args)
            return [r["doc"] for r in await cur.fetchall()]


class MemoryDocumentStore:
    def __init__(self) -> None:
        self._rows: dict[tuple[str, str], dict[str, Any]] = {}

    async def insert(self, kind: str, id: str, doc: dict[str, Any], *, client_id: str | None = None,
                     session_id: str | None = None) -> None:
        if (kind, id) in self._rows:
            raise InvariantViolation(f"{kind} {id} existiert bereits (parallele Änderung?)")
        self._rows[(kind, id)] = {"client_id": client_id, "session_id": session_id, "doc": copy.deepcopy(doc)}

    async def update(self, kind: str, id: str, doc: dict[str, Any], *, expect: dict[str, Any] | None = None) -> None:
        row = self._rows.get((kind, id))
        if row is None:
            raise NotFound(f"{kind} {id} nicht gefunden")
        if expect and any(row["doc"].get(k) != v for k, v in expect.items()):
            raise InvariantViolation(f"{kind} {id} wurde parallel geändert", expected=expect)
        row["doc"] = copy.deepcopy(doc)

    async def get(self, kind: str, id: str) -> dict[str, Any] | None:
        row = self._rows.get((kind, id))
        return copy.deepcopy(row["doc"]) if row else None

    async def find(self, kind: str, *, client_id: str | None = None,
                   session_id: str | None = None) -> list[dict[str, Any]]:
        return [copy.deepcopy(r["doc"]) for (k, _), r in self._rows.items() if k == kind
                and (client_id is None or r["client_id"] == client_id)
                and (session_id is None or r["session_id"] == session_id)]

    def clear(self) -> None:
        self._rows.clear()


# =========================================================================== AuditLog


class PgAuditLog:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def append(self, body: dict[str, Any]) -> dict[str, Any]:
        async with _conn(self._pool) as conn:
            await conn.execute("SELECT pg_advisory_xact_lock(%s)", (_AUDIT_LOCK,))
            cur = await conn.execute("SELECT hash FROM audit.audit_event ORDER BY seq DESC LIMIT 1")
            row = await cur.fetchone()
            prev = row["hash"] if row else GENESIS
            h = chain_hash(prev, body)
            cur = await conn.execute(
                "INSERT INTO audit.audit_event (occurred_at, session_id, actor, event_type, body, prev_hash, hash) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) RETURNING seq",
                (body["occurred_at"], body["session_id"], body["actor"], body["event_type"], Jsonb(body), prev, h))
            seq = (await cur.fetchone())["seq"]
        return {"seq": seq, "body": body, "prev_hash": prev, "hash": h}

    async def list(self, *, session_id: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        sql = "SELECT seq, body, prev_hash, hash FROM audit.audit_event"
        args: list[Any] = []
        if session_id:
            sql += " WHERE session_id = %s"
            args.append(session_id)
        sql += " ORDER BY seq DESC LIMIT %s"
        args.append(limit)
        async with _conn(self._pool) as conn:
            cur = await conn.execute(sql, args)
            return list(reversed(await cur.fetchall()))

    async def all_in_order(self) -> list[dict[str, Any]]:
        async with _conn(self._pool) as conn:
            cur = await conn.execute("SELECT seq, body, prev_hash, hash FROM audit.audit_event ORDER BY seq")
            return list(await cur.fetchall())


class MemoryAuditLog:
    def __init__(self) -> None:
        self._rows: list[dict[str, Any]] = []
        self._lock = asyncio.Lock()

    async def append(self, body: dict[str, Any]) -> dict[str, Any]:
        async with self._lock:
            prev = self._rows[-1]["hash"] if self._rows else GENESIS
            rec = {"seq": len(self._rows) + 1, "body": copy.deepcopy(body), "prev_hash": prev,
                   "hash": chain_hash(prev, body)}
            self._rows.append(rec)
            return copy.deepcopy(rec)

    async def list(self, *, session_id: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        rows = [r for r in self._rows if session_id is None or r["body"].get("session_id") == session_id]
        return copy.deepcopy(rows[-limit:])

    async def all_in_order(self) -> list[dict[str, Any]]:
        return copy.deepcopy(self._rows)

    def clear(self) -> None:
        self._rows.clear()


# =========================================================================== KnowledgeIndex (Postgres-Volltext)


class PgKnowledgeIndex:
    def __init__(self, pool: AsyncConnectionPool) -> None:
        self._pool = pool

    async def add(self, chunks: list[dict[str, Any]]) -> None:
        async with _conn(self._pool) as conn:
            for c in chunks:
                cur = await conn.execute(
                    "INSERT INTO knowledge.chunk (id, kind, product_id, source, locator, title, text, "
                    "version, valid_from, valid_until, content_hash) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                    "ON CONFLICT (id) DO UPDATE SET kind = EXCLUDED.kind, product_id = EXCLUDED.product_id, "
                    "source = EXCLUDED.source, locator = EXCLUDED.locator, title = EXCLUDED.title, text = EXCLUDED.text, "
                    "version = EXCLUDED.version, valid_from = EXCLUDED.valid_from, valid_until = EXCLUDED.valid_until, "
                    "content_hash = EXCLUDED.content_hash WHERE chunk.content_hash IS NULL "
                    "OR chunk.content_hash = EXCLUDED.content_hash",
                    (c["id"], c["kind"], c["product_id"], c["source"], c["locator"], c["title"], c["text"],
                     c["version"], c["valid_from"], c["valid_until"], c["content_hash"]))
                if cur.rowcount != 1:
                    raise InvariantViolation("Fundstellen-ID ist bereits mit anderem Inhalt belegt", locator=c["id"])

    async def search(self, query: str, *, kind: str, as_of: date, limit: int = 5,
                     product_ids: list[str] | None = None) -> list[dict[str, Any]]:
        terms = [t for t in re.findall(r"[\wäöüß]+", query) if len(t) >= 3]
        if not terms:
            return []
        sql = ("SELECT id, kind, product_id, source, locator, title, text, version, "
               "valid_from::text, valid_until::text, ts_rank_cd(tsv, q) AS score "
               "FROM knowledge.chunk, websearch_to_tsquery('german', %s) q WHERE kind = %s AND tsv @@ q "
               "AND (valid_from IS NULL OR valid_from <= %s) AND (valid_until IS NULL OR valid_until > %s)")
        args: list[Any] = [" or ".join(terms), kind, as_of, as_of]
        if product_ids:
            sql += " AND product_id = ANY(%s)"
            args.append(product_ids)
        sql += " ORDER BY score DESC, id LIMIT %s"
        args.append(limit)
        async with _conn(self._pool) as conn:
            cur = await conn.execute(sql, args)
            return [dict(r) for r in await cur.fetchall()]

    async def list(self) -> list[dict[str, Any]]:
        async with _conn(self._pool) as conn:
            cur = await conn.execute("SELECT id, kind, product_id, source, locator, title, text, version, "
                                     "valid_from, valid_until FROM knowledge.chunk ORDER BY id")
            return list(await cur.fetchall())

    async def missing_embeddings(self) -> list[dict[str, Any]]:
        async with _conn(self._pool) as conn:
            cur = await conn.execute("SELECT id, title, locator, text FROM knowledge.chunk WHERE embedding IS NULL ORDER BY id")
            return list(await cur.fetchall())

    async def set_embeddings(self, embeddings: dict[str, list[float]]) -> None:
        async with _conn(self._pool) as conn:
            async with conn.cursor() as cur:
                await cur.executemany("UPDATE knowledge.chunk SET embedding = %s::vector WHERE id = %s",
                                      [(json.dumps(vector), cid) for cid, vector in embeddings.items()])

    async def search_vectors(self, vector: list[float], *, kind: str, as_of: date, limit: int,
                             product_ids: list[str] | None = None) -> list[dict[str, Any]]:
        query = json.dumps(vector)
        sql = ("SELECT id, kind, product_id, source, locator, title, text, version, valid_from::text, valid_until::text, "
               "1 - (embedding <=> %s::vector) AS score FROM knowledge.chunk WHERE embedding IS NOT NULL AND kind = %s "
               "AND (valid_from IS NULL OR valid_from <= %s) AND (valid_until IS NULL OR valid_until > %s)")
        args: list[Any] = [query, kind, as_of, as_of]
        if product_ids:
            sql += " AND product_id = ANY(%s)"
            args.append(product_ids)
        sql += " ORDER BY embedding <=> %s::vector LIMIT %s"
        async with _conn(self._pool) as conn:
            cur = await conn.execute(sql, [*args, query, limit])
            return list(await cur.fetchall())

    async def get(self, chunk_id: str) -> dict[str, Any] | None:
        async with _conn(self._pool) as conn:
            cur = await conn.execute("SELECT * FROM knowledge.chunk WHERE id = %s", (chunk_id,))
            row = await cur.fetchone()
            return dict(row) if row else None

    async def count(self) -> int:
        async with _conn(self._pool) as conn:
            cur = await conn.execute("SELECT count(*) AS n FROM knowledge.chunk")
            return (await cur.fetchone())["n"]
