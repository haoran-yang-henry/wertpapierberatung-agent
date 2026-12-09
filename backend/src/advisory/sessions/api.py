from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from advisory.container import Container
from advisory.deps import container
from advisory.sessions.domain import AdvisorySession
from advisory.shared.kernel import Money

router = APIRouter(tags=["Sitzungen"])
C = Annotated[Container, Depends(container)]


class SessionIn(BaseModel):
    client_id: str
    advisor_id: str
    planned_amount_eur: Money | None = None


@router.post("/advisory-sessions", response_model=AdvisorySession, status_code=201)
async def start_session(body: SessionIn, c: C) -> AdvisorySession:
    c.profiling.client(body.client_id)
    return await c.sessions.start(client_id=body.client_id, advisor_id=body.advisor_id,
                                  planned_amount_eur=body.planned_amount_eur)


class AmountIn(BaseModel):
    planned_amount_eur: Money | None = Field(gt=0, decimal_places=2)  # null = Betrag noch offen


@router.patch("/advisory-sessions/{session_id}", response_model=AdvisorySession)
async def set_planned_amount(session_id: str, body: AmountIn, c: C) -> AdvisorySession:
    """Anlagebetrag der Beratung ändern (Profilbereich im Cockpit). Der Berater ergibt sich aus der Sitzung;
    bisherige Prüfungen mit anderem Betrag gelten danach nicht mehr für eine Empfehlung."""
    session = await c.sessions.get(session_id)
    return await c.sessions.update_planned_amount(session_id, body.planned_amount_eur, session.advisor_id)


@router.get("/advisory-sessions", response_model=list[AdvisorySession])
async def list_sessions(client_id: str, c: C) -> list[AdvisorySession]:
    c.profiling.client(client_id)  # unbekannter Kunde → 404
    return await c.sessions.for_client(client_id)


@router.get("/advisory-sessions/{session_id}", response_model=AdvisorySession)
async def get_session(session_id: str, c: C) -> AdvisorySession:
    return await c.sessions.get(session_id)
