"""Application Service F02."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from advisory.catalog.domain import ProductCatalog
from advisory.profiling.service import ProfilingService
from advisory.shared.kernel import DomainEvent, EventBus, InvariantViolation, NotFound
from advisory.shared.ports import DocumentStore
from advisory.suitability.domain import AssessmentReview, RuleSet, SuitabilityAssessment, assess_product

ASSESSMENT = "assessment"
ASSESSMENT_REVIEW = "assessment_review"


class SuitabilityService:
    def __init__(self, store: DocumentStore, bus: EventBus, catalog: ProductCatalog,
                 profiling: ProfilingService, ruleset: RuleSet) -> None:
        self._store, self._bus, self._catalog, self._profiling, self.ruleset = store, bus, catalog, profiling, ruleset

    async def assess(self, *, client_id: str, product_ids: list[str], amount_eur: Decimal | None,
                     session_id: str | None, purpose: str = "RECOMMENDATION",
                     actor: str = "system") -> list[SuitabilityAssessment]:
        profile, report = await self._profiling.validated(client_id)
        ProfilingService.ensure_valid(report)  # Vorbedingung: kein Prüflauf auf ungültigem Profil (409)
        profile_dict = profile.model_dump()
        context: dict[str, Any] = {"amount_eur": amount_eur, "profile_valid": report.status != "INVALID"}
        out = []
        for pid in product_ids:
            product = self._catalog.get(pid)
            a = assess_product(ruleset=self.ruleset, profile=profile_dict, product=product.model_dump(),
                               context=context, client_id=client_id, profile_version=profile.version,
                               session_id=session_id, amount_eur=amount_eur, purpose=purpose)
            await self._store.insert(ASSESSMENT, a.id, a.model_dump(mode="json"), client_id=client_id,
                                     session_id=session_id)
            await self._bus.publish(DomainEvent("SUITABILITY_ASSESSED", {
                "assessment_id": a.id, "client_id": client_id, "product_id": pid, "profile_version": profile.version,
                "amount_eur": amount_eur, "purpose": purpose, "status": a.status,
                "outcomes": {c.rule_id: c.outcome for c in a.criteria},
                "ruleset_version": a.ruleset_version, "ruleset_checksum": a.ruleset_checksum,
                "input_hash": a.input_hash}, session_id=session_id, actor=actor))
            out.append(a)
        return out

    async def get(self, assessment_id: str) -> SuitabilityAssessment:
        doc = await self._store.get(ASSESSMENT, assessment_id)
        if doc is None:
            raise NotFound(f"Eignungsprüfung {assessment_id} nicht gefunden", assessment_id=assessment_id)
        return SuitabilityAssessment.model_validate(doc)

    async def for_session(self, session_id: str) -> list[SuitabilityAssessment]:
        return [SuitabilityAssessment.model_validate(d) for d in await self._store.find(ASSESSMENT, session_id=session_id)]

    async def reviews_for_session(self, session_id: str) -> list[AssessmentReview]:
        """Freigaben des Beraters in dieser Sitzung (nur lesend; ``review`` legt eine Freigabe an)."""
        return [AssessmentReview.model_validate(d) for d in await self._store.find(ASSESSMENT_REVIEW, session_id=session_id)]

    async def review(self, assessment_id: str, *, session_id: str, client_id: str, advisor_id: str) -> AssessmentReview:
        result = await self.get(assessment_id)
        if result.session_id != session_id or result.client_id != client_id:
            raise NotFound("Prüfung gehört nicht zur Sitzung", assessment_id=assessment_id)
        if stored := await self._store.get(ASSESSMENT_REVIEW, assessment_id):
            return AssessmentReview.model_validate(stored)
        profile, validation = await self._profiling.validated(client_id)
        ProfilingService.ensure_valid(validation)
        if profile.version != result.profile_version:
            raise InvariantViolation("Das Profil wurde geändert. Bitte wiederholen Sie die Eignungsprüfung.")
        review = AssessmentReview(assessment_id=assessment_id, advisor_id=advisor_id, status=result.status)
        await self._store.insert(ASSESSMENT_REVIEW, assessment_id, review.model_dump(mode="json"),
                                 client_id=client_id, session_id=session_id)
        await self._bus.publish(DomainEvent("SUITABILITY_REVIEWED", {
            **review.model_dump(mode="json"), "ruleset_version": result.ruleset_version,
            "input_hash": result.input_hash, "rule_references": {c.rule_id: c.reference for c in result.criteria},
            "source_locators": {c.rule_id: c.locators for c in result.criteria},
        }, session_id=session_id, actor=advisor_id))
        return review
