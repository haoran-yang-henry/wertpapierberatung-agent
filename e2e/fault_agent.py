"""Nur für E2E-Tests: Agent-App mit Fehlerinjektion – nicht für den Betrieb.

Start (playwright.config.js): uvicorn fault_agent:app --app-dir e2e --port 18820
Steuerung je Test über POST /__faults:
* ``drop_after``: der nächste Nachrichten-Stream endet nach N SSE-Ereignissen (wie ein Proxy, der kappt)
* ``lose_confirm``: die nächste Core-Antwort auf ``confirm`` geht nach dem Commit verloren (503)
* ``slow_assess``: Sekunden Verzögerung je Eignungsprüfung (Seite mitten im Lauf neu laden)
"""

from __future__ import annotations

import asyncio
from typing import Any

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from advisory_agent.config import load_settings
from advisory_agent.core_client import CoreClient, CoreError
from advisory_agent.main import create_app

FAULTS: dict[str, Any] = {"drop_after": 0, "lose_confirm": False, "slow_assess": 0.0}


class FaultyCore(CoreClient):
    async def assess(self, *args: Any, **kwargs: Any) -> Any:
        await asyncio.sleep(float(FAULTS["slow_assess"]))
        return await super().assess(*args, **kwargs)

    async def confirm(self, *args: Any, **kwargs: Any) -> Any:
        response = await super().confirm(*args, **kwargs)
        if FAULTS["lose_confirm"]:
            FAULTS["lose_confirm"] = False
            raise CoreError(503, {"title": "Advisory Core nicht erreichbar",
                                  "detail": "Antwort nach dem Commit verloren (Fehlerinjektion)"})
        return response


class DropStream:
    """Beendet den nächsten SSE-Nachrichten-Stream nach ``drop_after`` Ereignissen; der Lauf selbst läuft weiter."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        limit = FAULTS["drop_after"]
        if not (scope["type"] == "http" and scope["method"] == "POST" and scope["path"].endswith("/messages") and limit):
            await self.app(scope, receive, send)
            return
        FAULTS["drop_after"] = 0
        events, closed = 0, False

        async def cut(message: Message) -> None:
            nonlocal events, closed
            if closed:
                return
            if message["type"] == "http.response.body":
                events += message.get("body", b"").count(b"\n\n")
                if events >= limit:
                    closed = True
                    await send({"type": "http.response.body", "body": message.get("body", b""), "more_body": False})
                    return
            await send(message)

        await self.app(scope, receive, cut)


settings = load_settings()
agent = create_app(settings, core=FaultyCore(settings.core_url))


@agent.post("/__faults")
async def set_faults(body: dict[str, Any]) -> dict[str, Any]:
    FAULTS.update({k: v for k, v in body.items() if k in FAULTS})
    return FAULTS


app = DropStream(agent)
