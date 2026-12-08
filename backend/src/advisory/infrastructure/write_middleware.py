"""ASGI-Middleware: schreibende Requests laufen in einer Transaktion und wirken mit Idempotency-Key genau einmal.

* Ein Request = eine Transaktion (Unit of Work): Fachänderung, Audit-Ereignis und gespeicherte Antwort werden
  gemeinsam committet. Fachliche Ablehnungen (4xx) werden committet – sie enthalten oft Nachweise, etwa
  ``EXPLANATION_REJECTED`` oder die Nachprüfung vor einer abgelehnten Bestätigung. Technische Fehler (5xx,
  Exceptions) rollen alles zurück.
* ``Idempotency-Key``: Wiederholt der Agent einen Aufruf (Resume eines Knotens, Fortsetzen nach Absturz, verlorene
  Antwort), liefert der Core die gespeicherte Antwort mit ``Idempotent-Replayed: true`` statt erneut zu schreiben.
  Derselbe Key mit anderem Inhalt wird mit 422 abgelehnt.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from advisory.infrastructure.stores import StoredResponse

WRITE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
MAX_KEY_LENGTH = 200


@dataclass
class _Response:
    status: int
    headers: list[tuple[bytes, bytes]] = field(default_factory=list)
    body: bytes = b""

    @property
    def media_type(self) -> str:
        return next((v.decode() for k, v in self.headers if k.lower() == b"content-type"), "application/json")


class WriteTransactionMiddleware:
    def __init__(self, app: ASGIApp, *, prefix: str, exclude: tuple[str, ...] = ()) -> None:
        self.app, self.prefix, self.exclude = app, prefix, exclude

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if (scope["type"] != "http" or scope["method"] not in WRITE_METHODS or not path.startswith(self.prefix)
                or path.startswith(self.exclude)):
            await self.app(scope, receive, send)
            return
        container = scope["app"].state.container
        body = await _read_body(receive)
        key = _header(scope, b"idempotency-key")
        if key is not None and not 0 < len(key) <= MAX_KEY_LENGTH:
            await _send(send, _problem(422, "Ungültiger Idempotency-Key", f"Erlaubt sind 1–{MAX_KEY_LENGTH} Zeichen",
                                       "idempotency-key-invalid", path))
            return
        fingerprint = hashlib.sha256(b"\n".join(
            [scope["method"].encode(), path.encode(), scope.get("query_string", b""), body])).hexdigest()
        response: _Response | None = None
        claimed = False
        try:
            async with container.uow() as tx:
                if key is not None:
                    stored = await container.idempotency.claim(key, fingerprint)
                    if stored is None:
                        claimed = True
                    elif stored.fingerprint != fingerprint:
                        response = _problem(422, "Idempotency-Key bereits verwendet",
                                            "Der Key gehört zu einer anderen Anfrage", "idempotency-key-reused", path)
                    else:
                        response = _Response(stored.status_code, [(b"content-type", stored.media_type.encode()),
                                                                  (b"idempotent-replayed", b"true")], stored.body)
                if response is None:
                    response = await _call(self.app, scope, receive, body)
                    if response.status >= 500:
                        tx.rollback_only = True
                    elif claimed:
                        await container.idempotency.complete(
                            key, StoredResponse(fingerprint, response.status, response.body, response.media_type))
        finally:
            if claimed:
                await container.idempotency.release(key)
        await _send(send, response)


async def _read_body(receive: Receive) -> bytes:
    chunks: list[bytes] = []
    while True:
        message = await receive()
        if message["type"] == "http.disconnect":
            break
        chunks.append(message.get("body", b""))
        if not message.get("more_body", False):
            break
    return b"".join(chunks)


async def _call(app: ASGIApp, scope: Scope, receive: Receive, body: bytes) -> _Response:
    """Ruft die App mit gepuffertem Body auf und sammelt die Antwort, damit erst nach dem Commit gesendet wird."""
    delivered = False
    response = _Response(500)

    async def replay() -> Message:
        nonlocal delivered
        if not delivered:
            delivered = True
            return {"type": "http.request", "body": body, "more_body": False}
        return await receive()

    async def capture(message: Message) -> None:
        if message["type"] == "http.response.start":
            response.status, response.headers = message["status"], list(message.get("headers", []))
        elif message["type"] == "http.response.body":
            response.body += message.get("body", b"")

    await app(scope, replay, capture)
    return response


async def _send(send: Send, response: _Response) -> None:
    headers = [(k, v) for k, v in response.headers if k.lower() != b"content-length"]
    headers.append((b"content-length", str(len(response.body)).encode()))
    await send({"type": "http.response.start", "status": response.status, "headers": headers})
    await send({"type": "http.response.body", "body": response.body})


def _header(scope: Scope, name: bytes) -> str | None:
    return next((v.decode("latin-1") for k, v in scope.get("headers", []) if k.lower() == name), None)


def _problem(status: int, title: str, detail: str, code: str, instance: str) -> _Response:
    body: dict[str, Any] = {"type": f"https://advisory.example/problems/{code}", "title": title, "status": status,
                            "detail": detail, "instance": instance}
    return _Response(status, [(b"content-type", b"application/problem+json")], json.dumps(body).encode())
