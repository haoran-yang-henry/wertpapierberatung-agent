"""Zugangsschutz für das öffentliche Deployment: Zugangscode im Header ``X-Access-Code`` für alle /agent/*-Aufrufe.

Reine ASGI-Middleware, damit SSE-Streams unverändert durchlaufen. Offen bleiben die Oberfläche (/, /static), /health
und /agent/config – die Oberfläche erfährt dort, dass ein Code nötig ist. CORS-Preflights (OPTIONS) beantwortet die
äußere CORS-Middleware; sie trägt keine Header und erreichen den Code-Vergleich deshalb nicht.
"""

from __future__ import annotations

import hmac
import json

from starlette.types import ASGIApp, Receive, Scope, Send

from advisory_agent.i18n import negotiate

HEADER = b"x-access-code"
OPEN_PATHS = frozenset({"/agent/config"})


class AccessCodeMiddleware:
    def __init__(self, app: ASGIApp, code: str) -> None:
        self.app = app
        self._code = code.encode()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = scope.get("path", "")
        if (scope["type"] != "http" or scope["method"] == "OPTIONS" or not path.startswith("/agent/")
                or path in OPEN_PATHS):
            await self.app(scope, receive, send)
            return
        headers = dict(scope["headers"])
        if hmac.compare_digest(headers.get(HEADER, b""), self._code):
            await self.app(scope, receive, send)
            return
        english = negotiate(headers.get(b"accept-language", b"").decode("latin-1")) == "en"
        body = json.dumps({
            "type": "about:blank",
            "title": "Access code required" if english else "Zugangscode erforderlich",
            "status": 401,
            "detail": ("Access code missing or wrong." if english
                       else "Der Zugangscode fehlt oder ist falsch."),
            "instance": path,
        }).encode()
        await send({"type": "http.response.start", "status": 401, "headers": [
            (b"content-type", b"application/problem+json"), (b"content-length", str(len(body)).encode()),
            (b"cache-control", b"no-store")]})
        await send({"type": "http.response.body", "body": body})
