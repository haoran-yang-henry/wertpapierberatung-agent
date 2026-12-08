from __future__ import annotations

from decimal import Decimal

from advisory.sessions.domain import AdvisorySession
from advisory.shared.kernel import DomainEvent, EventBus, InvariantViolation, NotFound, new_id
from advisory.shared.ports import DocumentStore

SESSION = "session"


class SessionService:
    def __init__(self, store: DocumentStore, bus: EventBus) -> None:
        self._store, self._bus = store, bus

    async def start(self, *, client_id: str, advisor_id: str, planned_amount_eur: Decimal | None) -> AdvisorySession:
        s = AdvisorySession(id=new_id("ses"), client_id=client_id, advisor_id=advisor_id,
                            planned_amount_eur=planned_amount_eur)
        await self._store.insert(SESSION, s.id, s.model_dump(mode="json"), client_id=client_id, session_id=s.id)
        await self._bus.publish(DomainEvent("SESSION_STARTED", {"client_id": client_id, "advisor_id": advisor_id,
                                                                "planned_amount_eur": planned_amount_eur},
                                            session_id=s.id, actor=advisor_id))
        return s

    async def get(self, session_id: str, *, client_id: str | None = None) -> AdvisorySession:
        doc = await self._store.get(SESSION, session_id)
        if doc is None:
            raise NotFound(f"Sitzung {session_id} nicht gefunden", session_id=session_id)
        session = AdvisorySession.model_validate(doc)
        if client_id is not None and session.client_id != client_id:
            raise InvariantViolation("Sitzung gehört zu einem anderen Kunden")
        return session

    async def for_client(self, client_id: str) -> list[AdvisorySession]:
        """Alle Sitzungen eines Kunden, neueste zuerst (Sitzungsverlauf im Berater-Cockpit)."""
        sessions = [AdvisorySession.model_validate(doc) for doc in await self._store.find(SESSION, client_id=client_id)]
        return sorted(sessions, key=lambda s: s.started_at, reverse=True)

    async def planned_amount(self, session_id: str) -> Decimal | None:
        try:
            return (await self.get(session_id)).planned_amount_eur
        except NotFound:
            return None

    async def update_planned_amount(self, session_id: str, amount: Decimal, actor: str) -> AdvisorySession:
        s = (await self.get(session_id)).model_copy(update={"planned_amount_eur": amount})
        await self._store.update(SESSION, s.id, s.model_dump(mode="json"))
        await self._bus.publish(DomainEvent("SESSION_AMOUNT_CHANGED", {"planned_amount_eur": amount},
                                            session_id=s.id, actor=actor))
        return s
