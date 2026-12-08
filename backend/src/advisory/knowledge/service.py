from __future__ import annotations

import json
import logging
from datetime import date
from pathlib import Path
from typing import Any

from advisory.knowledge.domain import KnowledgeChunk, LexicalIndex, active_on, rrf
from advisory.shared.kernel import Clock, InvariantViolation, NotFound, canonical_json, sha256_hex
from advisory.shared.ports import Embeddings, KnowledgeIndex

_PUBLIC = ("id", "kind", "source", "locator", "title", "text", "product_id", "score", "version", "valid_from", "valid_until")
log = logging.getLogger(__name__)


def _public(hit: dict[str, Any]) -> dict[str, Any]:
    return {k: hit.get(k) for k in _PUBLIC}


class KnowledgeService:
    def __init__(self, index: KnowledgeIndex | None, clock: Clock, embeddings: Embeddings | None = None) -> None:
        self._db = index          # Postgres-Volltext (optional)
        self._embeddings = embeddings
        self._clock = clock
        self._lex = LexicalIndex()  # immer verfügbar
        self._chunks: dict[str, dict[str, Any]] = {}

    async def seed(self, data_dir: Path) -> None:
        chunks: list[KnowledgeChunk] = []
        for kind, file in (("regulation", "regulatory.json"), ("product", "products.json")):
            for c in json.loads((data_dir / "documents" / file).read_text(encoding="utf-8"))["chunks"]:
                chunks.append(KnowledgeChunk.model_validate({"kind": kind, **c}))
        self._chunks.clear()
        self._lex = LexicalIndex()
        await self.ingest(chunks)
        if self._db is not None:
            for row in await self._db.list():
                chunk = KnowledgeChunk.model_validate(row).model_dump(mode="json")
                self._chunks[chunk["id"]] = chunk
                self._lex.add(chunk)

    async def ingest(self, chunks: list[KnowledgeChunk]) -> list[dict[str, Any]]:
        pending: dict[str, dict[str, Any]] = {}
        for item in chunks:
            chunk = item.model_dump(mode="json")
            existing = pending.get(item.id, self._chunks.get(item.id))
            if existing is not None and existing != chunk:
                raise InvariantViolation("Fundstellen-ID ist bereits mit anderem Inhalt belegt", locator=item.id)
            pending[item.id] = chunk
        if self._db is not None:
            await self._db.add([{**c, "content_hash": sha256_hex(canonical_json(c))} for c in pending.values()])
            await self._backfill_embeddings()
        for chunk in pending.values():
            self._chunks[chunk["id"]] = chunk
            self._lex.add(chunk)
        return [_public(c) for c in pending.values()]

    async def _backfill_embeddings(self) -> None:
        if self._db is None or self._embeddings is None:
            return
        missing = await self._db.missing_embeddings()
        for offset in range(0, len(missing), 16):
            batch = missing[offset:offset + 16]
            texts = [f"{c['title']}\n{c['locator']}\n{c['text']}" for c in batch]
            try:
                vectors = await self._embeddings.embed(texts)
            except (OSError, ValueError, TypeError):
                log.warning("BGE-M3 für die Indexierung nicht verfügbar. Volltextsuche bleibt aktiv.")
                return
            await self._db.set_embeddings({c["id"]: v for c, v in zip(batch, vectors, strict=True)})

    def status(self) -> dict[str, Any]:
        """Aktive Suchverfahren (wie in ``_search``) für die Architekturansicht – ohne Inhalte."""
        if self._db is None:
            methods = ["lexikalisch"]
        elif self._embeddings is not None:
            methods = ["Vektor (BGE-M3)", "Volltext (PostgreSQL)"]
        else:
            methods = ["Volltext (PostgreSQL)", "lexikalisch"]
        return {"chunks": len(self._chunks), "methods": methods, "fusion": "RRF" if len(methods) > 1 else None,
                "vector": self._db is not None and self._embeddings is not None}

    def documents(self) -> list[dict[str, Any]]:
        return [{k: chunk[k] for k in _PUBLIC if k not in {"text", "score"}}
                for chunk in sorted(self._chunks.values(), key=lambda c: c["id"])]

    async def _search(self, query: str, kind: str, limit: int, product_ids: list[str] | None,
                      as_of: date | None) -> list[dict[str, Any]]:
        day = as_of or self._clock.today()
        lexical = self._lex.search(query, kind=kind, as_of=day, limit=max(20, limit), product_ids=product_ids)
        if self._db is None:
            return [_public(h) for h in lexical[:limit]]
        fulltext = await self._db.search(query, kind=kind, as_of=day, limit=max(20, limit), product_ids=product_ids)
        if self._embeddings is not None and query.strip():
            try:
                [vector] = await self._embeddings.embed([query])
            except (OSError, ValueError, TypeError):
                log.warning("BGE-M3 für die Suche nicht verfügbar. Volltextsuche bleibt aktiv.")
            else:
                hits = await self._db.search_vectors(vector, kind=kind, as_of=day, limit=max(20, limit), product_ids=product_ids)
                return [_public(h) for h in rrf([hit for hit in hits if hit["score"] >= 0.45], fulltext, limit=limit)]
        return [_public(h) for h in rrf(fulltext, lexical, limit=limit)]

    async def search_regulations(self, query: str, limit: int = 5, *, as_of: date | None = None) -> list[dict[str, Any]]:
        return await self._search(query, "regulation", limit, None, as_of)

    async def search_products(self, query: str, *, product_ids: list[str] | None = None, limit: int = 5,
                              as_of: date | None = None) -> list[dict[str, Any]]:
        return await self._search(query, "product", limit, product_ids, as_of)

    async def passage(self, chunk_id: str, as_of: date | None = None) -> dict[str, Any]:
        hit = self._lex.get(chunk_id)
        if hit is None or hit["kind"] != "regulation" or not active_on(hit, as_of or self._clock.today()):
            raise NotFound(f"Fundstelle {chunk_id} nicht gefunden", locator=chunk_id)
        return _public(hit)
