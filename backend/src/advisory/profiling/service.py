"""Application Service F01: orchestriert Repository, Domänenlogik und Domain Events."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from decimal import Decimal
from typing import Any

from advisory.profiling.domain import (
    ClientProfile,
    ExtractedField,
    FieldDecision,
    ProfileEdit,
    ProfileExtraction,
    ProfileUpdateResult,
    RiskScoringScheme,
    SustainabilityPreference,
    ValidationReport,
    apply_decisions,
    build_extraction,
    validate_profile,
)
from advisory.shared.kernel import Clock, DomainEvent, EventBus, InvariantViolation, NotFound, utcnow
from advisory.shared.ports import DocumentStore

PROFILE, EXTRACTION = "profile", "extraction"


class ProfilingService:
    def __init__(self, store: DocumentStore, bus: EventBus, clock: Clock, scheme: RiskScoringScheme,
                 clients: list[dict[str, Any]],
                 planned_amount_of: Callable[[str], Awaitable[Decimal | None]] | None = None) -> None:
        self._store, self._bus, self._clock, self.scheme = store, bus, clock, scheme
        self._clients = {c["client_id"]: c for c in clients}
        self._planned_amount_of = planned_amount_of

    # ------------------------------------------------------------------ Lesen

    def client(self, client_id: str) -> dict[str, Any]:
        if client_id not in self._clients:
            raise NotFound(f"Kunde {client_id} nicht gefunden", client_id=client_id)
        return self._clients[client_id]

    def client_ids(self) -> list[str]:
        return list(self._clients)

    async def list_clients(self) -> list[dict[str, Any]]:
        out = []
        for c in self._clients.values():
            profile, report = await self.validated(c["client_id"])
            out.append({**c, "profile_version": profile.version, "risk_class": profile.risk_class,
                        "profile_status": report.status})
        return out

    async def versions(self, client_id: str) -> list[ClientProfile]:
        self.client(client_id)
        docs = await self._store.find(PROFILE, client_id=client_id)
        return sorted((ClientProfile.model_validate(d) for d in docs), key=lambda p: p.version)

    async def current(self, client_id: str) -> ClientProfile:
        versions = await self.versions(client_id)
        if not versions:
            raise NotFound(f"Kein Profil für Kunde {client_id}", client_id=client_id)
        return versions[-1]

    async def open_conflicts(self, client_id: str) -> list[str]:
        return [c for extraction in await self.conflicting_extractions(client_id) for c in extraction.open_conflicts]

    async def conflicting_extractions(self, client_id: str) -> list[ProfileExtraction]:
        docs = await self._store.find(EXTRACTION, client_id=client_id)
        return [item for doc in docs if (item := ProfileExtraction.model_validate(doc)).open_conflicts]

    async def edit(self, client_id: str, edit: ProfileEdit, *, advisor_id: str, session_id: str) -> ClientProfile:
        current = await self.current(client_id)
        if current.version != edit.base_version:
            raise InvariantViolation("Profil wurde geändert. Bitte öffnen Sie die Bearbeitung erneut.")
        conflicts = {item.id: item for item in await self.conflicting_extractions(client_id)}
        reviewed = set(edit.reviewed_extractions)
        if reviewed - conflicts.keys():
            raise InvariantViolation("Offene Hinweise haben sich geändert. Bitte öffnen Sie die Bearbeitung erneut.")

        changes = edit.model_dump(exclude_unset=True, exclude={"base_version", "reviewed_extractions"})
        if "sustainability_min_pct" in changes:
            minimum = changes.pop("sustainability_min_pct")
            changes["sustainability_pref"] = SustainabilityPreference(has_preference=minimum is not None, min_share_pct=minimum)
        for field in ("objectives", "knowledge"):
            if field in changes and changes[field] is None:
                changes.pop(field)
        if "risk_class" in changes and changes["risk_class"] != current.risk_class:
            changes["risk_answers"] = None  # Eine manuelle Einstufung ersetzt die alte Fragebogenbewertung.
        changed = sorted(key for key, value in changes.items() if getattr(current, key) != value)
        if not changed and not reviewed and current.confirmed_at == self._clock.today():
            return current

        now = utcnow()
        profile = ClientProfile.model_validate({**current.model_dump(), **changes, "version": current.version + 1,
            "source": "ADVISOR_CONFIRMED", "confirmed_at": self._clock.today(), "confirmed_by": advisor_id,
            "based_on_extraction": None, "created_at": now})
        await self._store.insert(PROFILE, profile.profile_id, profile.model_dump(mode="json"), client_id=client_id)
        for extraction_id in sorted(reviewed):
            extraction = conflicts[extraction_id]
            closed = extraction.model_copy(update={"status": "SUPERSEDED", "decided_at": now, "decided_by": advisor_id,
                                                  "resulting_version": profile.version})
            await self._store.update(EXTRACTION, extraction_id, closed.model_dump(mode="json"))
        await self._bus.publish(DomainEvent("PROFILE_VERSION_CONFIRMED", {
            "client_id": client_id, "from_version": current.version, "to_version": profile.version,
            "source": "MANUAL_EDIT", "changed_fields": changed, "reviewed_extractions": sorted(reviewed),
        }, session_id=session_id, actor=advisor_id))
        return profile

    async def validated(self, client_id: str, *, session_id: str | None = None,
                        actor: str = "system") -> tuple[ClientProfile, ValidationReport]:
        profile = await self.current(client_id)
        report = validate_profile(profile, self._clock.today(), open_conflicts=await self.open_conflicts(client_id),
                                  scheme=self.scheme)
        if session_id:  # Zugriff im Rahmen einer Beratung wird protokolliert
            await self._bus.publish(DomainEvent("PROFILE_VALIDATED", {
                "client_id": client_id, "profile_version": profile.version, "status": report.status,
                "findings": {f.check_id: f.severity for f in report.findings}}, session_id=session_id, actor=actor))
        return profile, report

    def validate(self, profile: ClientProfile) -> ValidationReport:
        return validate_profile(profile, self._clock.today(), scheme=self.scheme)

    # ------------------------------------------------------------------ Extraktion

    async def record_extraction(self, *, client_id: str, session_id: str | None, note: str,
                                fields: list[ExtractedField], not_mentioned: list[str],
                                extracted_by: dict[str, Any], actor: str = "agent") -> ProfileExtraction:
        profile = await self.current(client_id)
        planned = await self._planned_amount_of(session_id) if (session_id and self._planned_amount_of) else None
        extraction = build_extraction(client_id=client_id, session_id=session_id, note=note, profile=profile,
                                      fields=fields, not_mentioned=not_mentioned, extracted_by=extracted_by,
                                      planned_amount=planned, scheme=self.scheme)
        await self._store.insert(EXTRACTION, extraction.id, extraction.model_dump(mode="json"),
                                 client_id=client_id, session_id=session_id)
        await self._bus.publish(DomainEvent("PROFILE_EXTRACTION_RECORDED", {
            "extraction_id": extraction.id, "client_id": client_id, "base_version": profile.version,
            "note_hash": extraction.note_hash, "extracted_by": extracted_by,
            "changes": {c.change_id: f"{c.field}:{c.status}" for c in extraction.changes}},
            session_id=session_id, actor=actor))
        return extraction

    async def extraction(self, extraction_id: str) -> ProfileExtraction:
        doc = await self._store.get(EXTRACTION, extraction_id)
        if doc is None:
            raise NotFound(f"Extraktion {extraction_id} nicht gefunden", extraction_id=extraction_id)
        return ProfileExtraction.model_validate(doc)

    async def decide(self, extraction_id: str, decisions: list[FieldDecision], advisor_id: str) -> ProfileUpdateResult:
        extraction = await self.extraction(extraction_id)
        profile = await self.current(extraction.client_id)
        result = apply_decisions(extraction, profile, decisions, advisor_id=advisor_id,
                                 as_of=self._clock.today(), scheme=self.scheme)
        # insert() scheitert, falls parallel schon eine neue Version entstanden ist (optimistische Sperre)
        await self._store.insert(PROFILE, result.profile.profile_id, result.profile.model_dump(mode="json"),
                                 client_id=profile.client_id)
        await self._store.update(EXTRACTION, extraction.id, result.extraction.model_dump(mode="json"))
        await self._bus.publish(DomainEvent("PROFILE_VERSION_CONFIRMED", {
            "client_id": profile.client_id, "extraction_id": extraction.id,
            "from_version": profile.version, "to_version": result.profile.version,
            "decisions": [d.model_dump(mode="json") for d in decisions]},
            session_id=extraction.session_id, actor=advisor_id))
        return result

    # ------------------------------------------------------------------ Seed

    async def seed(self, profiles: list[dict[str, Any]]) -> None:
        for p in profiles:
            profile = ClientProfile.model_validate(p)
            if not await self._store.get(PROFILE, profile.profile_id):
                await self._store.insert(PROFILE, profile.profile_id, profile.model_dump(mode="json"),
                                         client_id=profile.client_id)

    @staticmethod
    def ensure_valid(report: ValidationReport) -> None:
        if report.status == "INVALID":
            raise InvariantViolation(
                "Kundenprofil ist ungültig – Eignungsprüfung und Empfehlung sind nicht zulässig",
                profile_status=report.status,
                findings=[f.model_dump() for f in report.findings if f.severity == "ERROR"])
