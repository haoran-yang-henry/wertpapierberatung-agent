"""Anti-Corruption Layer zum Advisory Core: der Agent kennt nur diese REST-Schnittstelle."""

from __future__ import annotations

import hashlib
import json
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Literal

import httpx


class CoreError(Exception):
    def __init__(self, status: int, problem: dict[str, Any]) -> None:
        super().__init__(f"{status}: {problem.get('detail') or problem}")
        self.status, self.problem = status, problem


@dataclass
class WriteScope:
    """Idempotenz-Präfix je Knotenausführung: ``thread_id:checkpoint_ns`` (enthält die LangGraph-Task-ID).

    LangGraph führt einen Knoten bei Resume nach ``interrupt`` und beim Fortsetzen nach Absturz mit derselben Task-ID
    erneut aus. Der n-te schreibende Core-Aufruf erhält deshalb denselben Key – der Core liefert die gespeicherte
    Antwort statt erneut zu schreiben (genau einmal wirksam)."""

    prefix: str
    count: int = 0

    def key(self, content: Any = None) -> str:
        n, self.count = self.count, self.count + 1
        if content is None:
            return f"{self.prefix}:{n}"
        digest = hashlib.sha256(json.dumps(content, sort_keys=True, default=str).encode()).hexdigest()[:16]
        return f"{self.prefix}:{n}:{digest}"


WRITE_SCOPE: ContextVar[WriteScope | None] = ContextVar("core_write_scope", default=None)
# position: Fachschreibzugriffe – ihr Body stammt aus dem Checkpoint, ist also bei Wiederholung identisch.
# content:  reine Audit-Ereignisse des Agenten – eine neue LLM-Entscheidung nach Absturz wird als neues Ereignis
#           erfasst, eine identische Wiederholung nicht doppelt.
KeyMode = Literal["position", "content"]


class CoreClient:
    def __init__(self, base_url: str, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._http = httpx.AsyncClient(base_url=f"{base_url.rstrip('/')}/api/v1", transport=transport, timeout=30)

    async def close(self) -> None:
        await self._http.aclose()

    async def _call(self, method: str, path: str, *, idempotent: KeyMode | None = None, raw: bool = False,
                    **kw: Any) -> Any:
        scope = WRITE_SCOPE.get()
        if idempotent and scope is not None:
            key = scope.key(kw.get("json") if idempotent == "content" else None)
            kw["headers"] = {**kw.get("headers", {}), "Idempotency-Key": key}
        try:
            r = await self._http.request(method, path, **kw)
        except httpx.RequestError as exc:
            raise CoreError(503, {"type": "https://advisory.example/problems/core-unavailable",
                                  "title": "Advisory Core nicht verfügbar", "status": 503,
                                  "detail": "Bitte versuchen Sie es erneut", "instance": path}) from exc
        if r.status_code >= 400:
            try:
                problem = r.json()
            except ValueError:
                problem = {"detail": r.text}
            raise CoreError(r.status_code, problem)
        return r if raw else r.json()

    # Sitzung / F01
    async def start_session(self, client_id: str, advisor_id: str, planned_amount_eur: float | None) -> dict[str, Any]:
        return await self._call("POST", "/advisory-sessions", idempotent="position", json={
            "client_id": client_id, "advisor_id": advisor_id, "planned_amount_eur": planned_amount_eur})

    async def session(self, session_id: str) -> dict[str, Any]:
        return await self._call("GET", f"/advisory-sessions/{session_id}")

    async def documentation(self, session_id: str) -> httpx.Response:
        """Beratungsdokumentation der Sitzung (HTML-Datei des Documentation Service, mit Content-Disposition)."""
        return await self._call("GET", f"/advisory-sessions/{session_id}/documentation", raw=True)

    async def set_planned_amount(self, session_id: str, amount: float | None) -> dict[str, Any]:
        return await self._call("PATCH", f"/advisory-sessions/{session_id}", json={"planned_amount_eur": amount})

    async def sessions_for_client(self, client_id: str) -> list[dict[str, Any]]:
        return await self._call("GET", "/advisory-sessions", params={"client_id": client_id})

    async def clients(self) -> list[dict[str, Any]]:
        return await self._call("GET", "/clients")

    async def profile(self, client_id: str, session_id: str | None = None) -> dict[str, Any]:
        return await self._call("GET", f"/clients/{client_id}/profile",
                                params={"session_id": session_id} if session_id else None)

    async def profile_options(self) -> dict[str, list[str]]:
        return await self._call("GET", "/profiles/options")

    async def profile_versions(self, client_id: str) -> list[dict[str, Any]]:
        return await self._call("GET", f"/clients/{client_id}/profile/versions")

    async def profile_conflicts(self, client_id: str) -> list[dict[str, Any]]:
        return await self._call("GET", f"/clients/{client_id}/profile/conflicts")

    async def edit_profile(self, client_id: str, session_id: str, fields: dict[str, Any]) -> dict[str, Any]:
        return await self._call("PATCH", f"/clients/{client_id}/profile", json={**fields, "session_id": session_id})

    async def record_extraction(self, **body: Any) -> dict[str, Any]:
        return await self._call("POST", "/profiles/extractions", idempotent="position", json=body)

    async def extraction(self, extraction_id: str) -> dict[str, Any]:
        return await self._call("GET", f"/profiles/extractions/{extraction_id}")

    async def decide_extraction(self, extraction_id: str, decisions: list[dict[str, Any]]) -> dict[str, Any]:
        """Der Core ordnet die Entscheidung dem Berater der Sitzung zu (keine Berater-ID im Body)."""
        return await self._call("POST", f"/profiles/extractions/{extraction_id}/decision", idempotent="position",
                                json={"decisions": decisions})

    # Katalog / F02
    async def products(self) -> list[dict[str, Any]]:
        return await self._call("GET", "/products")

    async def resolve_product(self, ref: str) -> dict[str, Any]:
        return await self._call("GET", "/products/resolve", params={"ref": ref})

    async def assess(self, client_id: str, product_ids: list[str], amount_eur: float | None, session_id: str,
                     purpose: str = "RECOMMENDATION") -> list[dict[str, Any]]:
        return await self._call("POST", "/suitability/assessments", idempotent="position", json={
            "client_id": client_id, "product_ids": product_ids, "amount_eur": amount_eur,
            "session_id": session_id, "purpose": purpose})

    async def assessment(self, assessment_id: str) -> dict[str, Any]:
        return await self._call("GET", f"/suitability/assessments/{assessment_id}")

    async def review_assessment(self, assessment_id: str, session_id: str) -> dict[str, Any]:
        return await self._call("POST", f"/suitability/assessments/{assessment_id}/review", idempotent="position",
                                json={"session_id": session_id})

    async def search_regulations(self, query: str, limit: int = 4) -> list[dict[str, Any]]:
        return await self._call("POST", "/regulations/search", json={"query": query, "limit": limit})

    async def search_products(self, query: str, limit: int = 4) -> list[dict[str, Any]]:
        return await self._call("POST", "/products/search", json={"query": query, "limit": limit})

    # F03
    async def propose(self, session_id: str, client_id: str, assessment_ids: list[str], themes: list[str]) -> dict[str, Any]:
        return await self._call("POST", "/recommendations", idempotent="position", json={
            "session_id": session_id, "client_id": client_id, "assessment_ids": assessment_ids, "themes": themes})

    async def recommendation(self, recommendation_id: str) -> dict[str, Any]:
        return await self._call("GET", f"/recommendations/{recommendation_id}")

    async def facts(self, recommendation_id: str) -> dict[str, Any]:
        return await self._call("GET", f"/recommendations/{recommendation_id}/facts")

    async def attach_explanation(self, recommendation_id: str, paragraphs: list[dict[str, str]],
                                 generated_by: dict[str, Any]) -> dict[str, Any]:
        return await self._call("POST", f"/recommendations/{recommendation_id}/explanation", idempotent="position",
                                json={"paragraphs": paragraphs, "generated_by": generated_by})

    async def template_explanation(self, recommendation_id: str, reason: str) -> dict[str, Any]:
        return await self._call("POST", f"/recommendations/{recommendation_id}/explanation/template",
                                idempotent="position", json={"reason": reason})

    async def confirm(self, recommendation_id: str, selections: list[dict[str, Any]]) -> dict[str, Any]:
        """Der Core ordnet die Bestätigung dem Berater der Sitzung zu (keine Berater-ID im Body)."""
        return await self._call("POST", f"/recommendations/{recommendation_id}/confirm", idempotent="position",
                                json={"selections": selections})

    # Audit
    async def agent_event(self, event_type: str, session_id: str | None, payload: dict[str, Any]) -> dict[str, Any]:
        return await self._call("POST", "/audit/agent-events", idempotent="content",
                                json={"event_type": event_type, "session_id": session_id, "payload": payload})

    async def audit_events(self, session_id: str | None = None) -> list[dict[str, Any]]:
        return await self._call("GET", "/audit/events", params={"session_id": session_id} if session_id else None)

    async def audit_verify(self) -> dict[str, Any]:
        return await self._call("GET", "/audit/verify")

    async def system_info(self) -> dict[str, Any]:
        return await self._call("GET", "/system/info")

    async def dev_reset(self) -> dict[str, Any]:
        return await self._call("POST", "/dev/reset")
