from __future__ import annotations

from datetime import datetime
from typing import Any

from advisory.audit.domain import AGENT_EVENT_TYPES, verify_chain
from advisory.shared.kernel import DomainEvent, PolicyViolation, to_jsonable, utcnow
from advisory.shared.ports import AuditLog


class AuditService:
    def __init__(self, log: AuditLog) -> None:
        self._log = log

    async def on_event(self, e: DomainEvent) -> None:
        await self.append(e.type, e.payload, session_id=e.session_id, actor=e.actor, occurred_at=e.occurred_at)

    async def append(self, event_type: str, payload: dict[str, Any], *, session_id: str | None, actor: str,
                     occurred_at: datetime | None = None) -> dict[str, Any]:
        body = to_jsonable({"event_type": event_type, "session_id": session_id, "actor": actor,
                            "occurred_at": (occurred_at or utcnow()).isoformat(), "payload": payload})
        return await self._log.append(body)

    async def append_agent_event(self, event_type: str, payload: dict[str, Any], session_id: str | None) -> dict[str, Any]:
        if event_type not in AGENT_EVENT_TYPES:
            raise PolicyViolation(f"Unbekannter Agent-Ereignistyp {event_type}", allowed=sorted(AGENT_EVENT_TYPES))
        return await self.append(event_type, payload, session_id=session_id, actor="agent")

    async def events(self, session_id: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
        return await self._log.list(session_id=session_id, limit=limit)

    async def verify(self) -> dict[str, Any]:
        return verify_chain(await self._log.all_in_order())
