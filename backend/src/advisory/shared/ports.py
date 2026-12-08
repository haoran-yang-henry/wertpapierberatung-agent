"""Ports (hexagonale Architektur): die Anwendungsschicht kennt nur diese Protokolle,
die Infrastruktur liefert Postgres- und In-Memory-Implementierungen."""

from __future__ import annotations

from datetime import date
from typing import Any, Protocol


class DocumentStore(Protocol):
    """Speichert Aggregate als JSON-Dokumente (Postgres: JSONB in advisory.aggregate)."""

    async def insert(self, kind: str, id: str, doc: dict[str, Any], *, client_id: str | None = None,
                     session_id: str | None = None) -> None:
        """Legt ein neues Aggregat an. Existiert (kind, id) schon → InvariantViolation (optimistische Sperre)."""

    async def update(self, kind: str, id: str, doc: dict[str, Any], *, expect: dict[str, Any] | None = None) -> None:
        """``expect``: Felder, die das gespeicherte Dokument noch haben muss (optimistische Sperre), sonst 409."""
        ...

    async def get(self, kind: str, id: str) -> dict[str, Any] | None: ...

    async def find(self, kind: str, *, client_id: str | None = None,
                   session_id: str | None = None) -> list[dict[str, Any]]:
        """In Anlagereihenfolge."""


class AuditLog(Protocol):
    async def append(self, body: dict[str, Any]) -> dict[str, Any]:
        """Hängt ein Ereignis an die Hash-Kette an und gibt den gespeicherten Datensatz (inkl. seq, hash) zurück."""

    async def list(self, *, session_id: str | None = None, limit: int = 500) -> list[dict[str, Any]]: ...

    async def all_in_order(self) -> list[dict[str, Any]]: ...


class KnowledgeIndex(Protocol):
    async def add(self, chunks: list[dict[str, Any]]) -> None: ...

    async def search(self, query: str, *, kind: str, as_of: date, limit: int = 5,
                     product_ids: list[str] | None = None) -> list[dict[str, Any]]: ...

    async def list(self) -> list[dict[str, Any]]: ...

    async def missing_embeddings(self) -> list[dict[str, Any]]: ...

    async def set_embeddings(self, embeddings: dict[str, list[float]]) -> None: ...

    async def search_vectors(self, vector: list[float], *, kind: str, as_of: date, limit: int,
                             product_ids: list[str] | None = None) -> list[dict[str, Any]]: ...

    async def get(self, chunk_id: str) -> dict[str, Any] | None: ...

    async def count(self) -> int: ...


class Embeddings(Protocol):
    async def embed(self, texts: list[str]) -> list[list[float]]: ...
