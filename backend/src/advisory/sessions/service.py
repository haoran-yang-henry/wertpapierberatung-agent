from __future__ import annotations

from decimal import Decimal

from advisory.sessions.domain import AdvisorySession
from advisory.shared.kernel import DomainEvent, EventBus, Forbidden, InvariantViolation, NotFound, new_id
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

    async def advisor_for(self, session_id: str | None, claimed: str | None = None) -> str:
        """Wer eine Freigabe erteilt, ergibt sich aus der Sitzung – nicht aus dem Request-Body. Eine abweichende
        Angabe wird abgelehnt (im Zielbild kommt die Identität aus dem IAM-Token, Folie 7)."""
        if session_id is None:
            if not claimed:
                raise InvariantViolation("Freigabe ohne Beratungssitzung: Berater unbekannt")
            return claimed
        advisor = (await self.get(session_id)).advisor_id
        if claimed and claimed != advisor:
            raise Forbidden("Berater gehört nicht zu dieser Sitzung", session_id=session_id)
        return advisor

    async def for_client(self, client_id: str) -> list[AdvisorySession]:
        """Alle Sitzungen eines Kunden, neueste zuerst (Sitzungsverlauf im Berater-Cockpit)."""
        sessions = [AdvisorySession.model_validate(doc) for doc in await self._store.find(SESSION, client_id=client_id)]
        return sorted(sessions, key=lambda s: s.started_at, reverse=True)

    async def planned_amount(self, session_id: str) -> Decimal | None:
        try:
            return (await self.get(session_id)).planned_amount_eur
        except NotFound:
            return None

    async def update_planned_amount(self, session_id: str, amount: Decimal | None, actor: str) -> AdvisorySession:
        """Anlagebetrag dieser Beratung (R-03). Er gehört zur Sitzung, nicht zum Profil: keine neue Profilversion.
        ``None`` = Betrag noch offen (R-03 → Prüfung erforderlich). Unveränderter Betrag → kein Ereignis."""
        current = await self.get(session_id)
        if current.planned_amount_eur == amount:
            return current
        s = current.model_copy(update={"planned_amount_eur": amount})
        await self._store.update(SESSION, s.id, s.model_dump(mode="json"))
        await self._bus.publish(DomainEvent("SESSION_AMOUNT_CHANGED", {"planned_amount_eur": amount,
                                                                       "previous_amount_eur": current.planned_amount_eur},
                                            session_id=s.id, actor=actor))
        return s
