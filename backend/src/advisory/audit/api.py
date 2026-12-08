from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from advisory.container import Container
from advisory.deps import container

router = APIRouter(tags=["Audit"])
C = Annotated[Container, Depends(container)]


class AgentEventIn(BaseModel):
    event_type: str
    session_id: str | None = None
    payload: dict[str, Any] = {}


@router.get("/audit/events")
async def events(c: C, session_id: str | None = None, limit: int = 500) -> list[dict[str, Any]]:
    return await c.audit.events(session_id, limit)


@router.get("/audit/verify")
async def verify(c: C) -> dict[str, Any]:
    """Prüft die gesamte Hash-Kette (SHA-256, append-only)."""
    return await c.audit.verify()


@router.post("/audit/agent-events", status_code=201)
async def agent_event(body: AgentEventIn, c: C) -> dict[str, Any]:
    """Der Agent schreibt eigene Ereignisse (Routing, Guards, HITL) in dieselbe Kette."""
    rec = await c.audit.append_agent_event(body.event_type, body.payload, body.session_id)
    return {"seq": rec["seq"], "hash": rec["hash"]}
