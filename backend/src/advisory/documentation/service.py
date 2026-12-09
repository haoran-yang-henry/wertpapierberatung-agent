from __future__ import annotations

from advisory.audit.service import AuditService
from advisory.documentation.domain import DocumentationFile, SessionRecord, render_documentation
from advisory.profiling.service import ProfilingService
from advisory.recommendation.service import RecommendationService
from advisory.sessions.service import SessionService
from advisory.shared.kernel import Clock, utcnow
from advisory.suitability.service import SuitabilityService


class DocumentationService:
    """Beratungsdokumentation einer Sitzung (Folie 7: Documentation Service). Liest nur – schreibt nichts, auch kein
    Audit-Ereignis; das Dokument zeigt den Audit-Trail der Sitzung und den Zustand der Hash-Kette."""

    def __init__(self, sessions: SessionService, profiling: ProfilingService, suitability: SuitabilityService,
                 recommendations: RecommendationService, audit: AuditService, clock: Clock) -> None:
        self._sessions, self._profiling, self._suitability = sessions, profiling, suitability
        self._recommendations, self._audit, self._clock = recommendations, audit, clock

    async def for_session(self, session_id: str) -> DocumentationFile:
        session = await self._sessions.get(session_id)
        client_id = session.client_id
        assessments = sorted(await self._suitability.for_session(session_id), key=lambda a: a.created_at)
        recommendations = sorted(await self._recommendations.for_session(session_id), key=lambda r: r.created_at)
        reviews = sorted(await self._suitability.reviews_for_session(session_id), key=lambda v: v.reviewed_at)
        current, validation = await self._profiling.validated(client_id)  # ohne session_id: kein Audit-Ereignis
        used = {a.profile_version for a in assessments} | {r.profile_version for r in recommendations}
        version = max(used) if used else current.version
        profile = next((p for p in await self._profiling.versions(client_id) if p.version == version), current)
        record = SessionRecord(
            session=session, client_label=self._profiling.client(client_id).get("label") or f"Kunde {client_id}",
            profile=profile, current_version=current.version,
            validation=validation if profile.version == current.version else None,
            assessments=assessments, reviews=reviews, recommendations=recommendations,
            audit_events=await self._audit.events(session_id, limit=1000), chain=await self._audit.verify(),
            as_of=self._clock.today(), generated_at=utcnow())
        return render_documentation(record)
