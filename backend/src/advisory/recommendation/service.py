"""Application Service F03."""

from __future__ import annotations

from typing import Any

from advisory.catalog.domain import ProductCatalog
from advisory.knowledge.service import KnowledgeService
from advisory.profiling.domain import ClientProfile
from advisory.profiling.service import ProfilingService
from advisory.recommendation.domain import (
    Confirmation,
    Explanation,
    ExplanationParagraph,
    ExplanationPolicy,
    FitWeights,
    Recommendation,
    Selection,
    build_recommendation,
    compose,
    facts_for,
    template_paragraphs,
    validate_selection,
)
from advisory.sessions.service import SessionService
from advisory.shared.kernel import DomainEvent, EventBus, InvariantViolation, NotFound, PolicyViolation, D, to_jsonable
from advisory.shared.ports import DocumentStore
from advisory.suitability.domain import SuitabilityAssessment, portfolio_check
from advisory.suitability.service import SuitabilityService

RECOMMENDATION = "recommendation"


PROPOSED = {"status": "PROPOSED"}  # Bestätigung und Begründung nur auf einem offenen Vorschlag (parallel: 409)


class RecommendationService:
    def __init__(self, store: DocumentStore, bus: EventBus, catalog: ProductCatalog, profiling: ProfilingService,
                 suitability: SuitabilityService, knowledge: KnowledgeService, sessions: SessionService,
                 weights: FitWeights) -> None:
        self._store, self._bus, self._catalog = store, bus, catalog
        self._profiling, self._suitability, self._knowledge, self._sessions = profiling, suitability, knowledge, sessions
        self.weights = weights
        self.policy = ExplanationPolicy(catalog.list(marketable_only=False))

    # ------------------------------------------------------------------ Vorschlag

    async def propose(self, *, session_id: str, client_id: str, assessment_ids: list[str], themes: list[str],
                      actor: str = "system") -> Recommendation:
        session = await self._sessions.get(session_id, client_id=client_id)
        profile, report = await self._profiling.validated(client_id)
        ProfilingService.ensure_valid(report)
        assessments = [await self._suitability.get(i) for i in assessment_ids]
        if not assessments:
            raise InvariantViolation("Keine Eignungsprüfungen übergeben")
        if any(assessment.purpose in {"ASSESSMENT", "DEMO"} for assessment in assessments):
            raise InvariantViolation("Einzelprüfungen sind vom Empfehlungslauf getrennt")
        # Eine Empfehlung stützt sich nur auf Prüfungen dieser Sitzung mit deren Anlagebetrag: Betragsabhängige Regeln
        # (R-03) gelten sonst für einen anderen Betrag als den, der empfohlen wird.
        foreign = [a.id for a in assessments if a.session_id != session_id]
        if foreign:
            raise InvariantViolation("Prüfungen stammen aus einer anderen Sitzung", foreign_assessments=foreign)
        other_amount = [a.id for a in assessments if a.amount_eur != session.planned_amount_eur]
        if other_amount:
            raise InvariantViolation("Prüfungen gelten für einen anderen Anlagebetrag als die Sitzung",
                                     stale_assessments=other_amount, planned_amount_eur=session.planned_amount_eur)
        pref = profile.sustainability_pref
        requested = {t.strip() for t in themes if t.strip()} | ({"Nachhaltigkeit"} if pref and pref.has_preference else set())
        products = {p.id: p for p in self._catalog.list(marketable_only=False)}
        evidence: dict[str, list[dict[str, Any]]] = {}
        for a in assessments:
            if a.status == "SUITABLE":
                hits = await self._knowledge.search_products(" ".join([*sorted(requested), products[a.product_id].name]),
                                                             product_ids=[a.product_id], limit=1)
                evidence[a.product_id] = hits
        rec = build_recommendation(
            session_id=session_id, client_id=client_id, client_label=self._profiling.client(client_id)["label"],
            profile_version=profile.version, client_risk_class=profile.risk_class or "A",
            sustainability_min_pct=pref.min_share_pct if pref and pref.has_preference else None,
            planned_amount_eur=session.planned_amount_eur, assessments=assessments, products=products,
            requested_themes=requested, weights=self.weights, evidence=evidence)
        await self._store.insert(RECOMMENDATION, rec.id, rec.model_dump(mode="json"), client_id=client_id,
                                 session_id=session_id)
        await self._bus.publish(DomainEvent("RECOMMENDATION_PROPOSED", {
            "recommendation_id": rec.id, "profile_version": rec.profile_version,
            "candidates": [{"product_id": c.product_id, "fit": c.fit.total, "assessment_id": c.assessment_id}
                           for c in rec.candidates],
            "excluded": [e.product_id for e in rec.excluded],
            "review_required": [r.product_id for r in rec.review_required],
            "fit_weights_version": rec.fit_weights_version}, session_id=session_id, actor=actor))
        return rec

    async def for_session(self, session_id: str) -> list[Recommendation]:
        return [Recommendation.model_validate(d) for d in await self._store.find(RECOMMENDATION, session_id=session_id)]

    async def get(self, recommendation_id: str) -> Recommendation:
        doc = await self._store.get(RECOMMENDATION, recommendation_id)
        if doc is None:
            raise NotFound(f"Empfehlung {recommendation_id} nicht gefunden", recommendation_id=recommendation_id)
        return Recommendation.model_validate(doc)

    async def _context(self, rec: Recommendation) -> tuple[dict[str, Any], dict[str, SuitabilityAssessment], ClientProfile]:
        products = {p.id: p for p in self._catalog.list(marketable_only=False)}
        ids = [c.assessment_id for c in rec.candidates]
        assessments = {i: await self._suitability.get(i) for i in ids}
        profile = next(p for p in await self._profiling.versions(rec.client_id) if p.version == rec.profile_version)
        return products, assessments, profile

    async def facts(self, recommendation_id: str) -> dict[str, Any]:
        rec = await self.get(recommendation_id)
        products, assessments, profile = await self._context(rec)
        return facts_for(rec, products, profile.model_dump(), assessments)

    # ------------------------------------------------------------------ Begründung

    async def attach_explanation(self, recommendation_id: str, paragraphs: list[ExplanationParagraph],
                                 generated_by: dict[str, Any], actor: str = "agent") -> Recommendation:
        rec = await self.get(recommendation_id)
        if rec.status != "PROPOSED":
            raise InvariantViolation("Empfehlung ist bereits bestätigt")
        products, assessments, profile = await self._context(rec)
        facts = facts_for(rec, products, profile.model_dump(), assessments)
        violations = self.policy.check(rec, paragraphs, facts)
        if violations:
            rec = rec.model_copy(update={"rejected_explanations": rec.rejected_explanations + 1})
            await self._store.update(RECOMMENDATION, rec.id, rec.model_dump(mode="json"), expect=PROPOSED)
            await self._bus.publish(DomainEvent("EXPLANATION_REJECTED", {
                "recommendation_id": rec.id, "generated_by": generated_by,
                "violations": [v.model_dump() for v in violations]}, session_id=rec.session_id, actor=actor))
            raise PolicyViolation("Begründung verletzt Ausgabe-Guards", violations=[v.model_dump() for v in violations])
        return await self._store_explanation(rec, paragraphs, generated_by, actor)

    async def attach_template(self, recommendation_id: str, actor: str = "agent", reason: str | None = None) -> Recommendation:
        rec = await self.get(recommendation_id)
        if rec.status != "PROPOSED":
            raise InvariantViolation("Empfehlung ist bereits bestätigt")
        products, assessments, _ = await self._context(rec)
        paragraphs = template_paragraphs(rec, products, assessments)
        return await self._store_explanation(rec, paragraphs, {"model": "template", "prompt_version": "template@1",
                                                               "reason": reason}, actor)

    async def _store_explanation(self, rec: Recommendation, paragraphs: list[ExplanationParagraph],
                                 generated_by: dict[str, Any], actor: str) -> Recommendation:
        order = {c.product_id: c.rank for c in rec.candidates}
        paragraphs = sorted(paragraphs, key=lambda p: order.get(p.product_id, 99))
        explanation = Explanation(paragraphs=paragraphs, text=compose(rec, paragraphs), generated_by=generated_by)
        rec = rec.model_copy(update={"explanation": explanation})
        await self._store.update(RECOMMENDATION, rec.id, rec.model_dump(mode="json"), expect=PROPOSED)
        await self._bus.publish(DomainEvent("EXPLANATION_ACCEPTED", {
            "recommendation_id": rec.id, "generated_by": generated_by,
            "paragraph_chars": {p.product_id: len(p.text) for p in paragraphs}}, session_id=rec.session_id, actor=actor))
        return rec

    # ------------------------------------------------------------------ Bestätigung

    async def confirm(self, recommendation_id: str, selections: list[Selection], advisor_id: str) -> Recommendation:
        rec = await self.get(recommendation_id)
        validate_selection(rec, selections)
        profile, report = await self._profiling.validated(rec.client_id)
        ProfilingService.ensure_valid(report)
        if profile.version != rec.profile_version:
            raise InvariantViolation("Profil wurde seit der Empfehlung geändert – bitte neue Empfehlung anfordern",
                                     recommendation_version=rec.profile_version, current_version=profile.version)
        recheck: list[SuitabilityAssessment] = []
        for s in selections:  # Nachprüfung mit dem konkreten Betrag je Position
            recheck += await self._suitability.assess(client_id=rec.client_id, product_ids=[s.product_id],
                                                      amount_eur=D(s.amount_eur), session_id=rec.session_id,
                                                      purpose="SELECTION", actor=advisor_id)
        failed = [a for a in recheck if a.status != "SUITABLE"]
        if failed:
            raise InvariantViolation("Nachprüfung mit konkreten Beträgen nicht bestanden", recheck=[
                {"product_id": a.product_id, "status": a.status, "assessment_id": a.id,
                 "rules": [f"{c.rule_id}: {c.detail}" for c in a.criteria if c.outcome != "PASS"]} for a in failed])
        positions = [(self._catalog.get(s.product_id).name, self._catalog.get(s.product_id).risk_class or "E",
                      D(s.amount_eur)) for s in selections]
        r03p = portfolio_check(self._suitability.ruleset, loss_capacity_eur=profile.loss_capacity_eur, positions=positions)
        if r03p.outcome != "PASS":
            raise InvariantViolation("Portfolioprüfung R-03P nicht bestanden", portfolio_check=r03p.model_dump(mode="json"))
        confirmation = Confirmation(
            selections=to_jsonable([{"product_id": s.product_id, "product_name": self._catalog.get(s.product_id).name,
                                     "amount_eur": s.amount_eur, "assessment_id": a.id}
                                    for s, a in zip(selections, recheck, strict=True)]),
            recheck_assessment_ids=[a.id for a in recheck], portfolio_check=r03p, advisor_id=advisor_id)
        rec = rec.model_copy(update={"status": "CONFIRMED", "confirmation": confirmation})
        await self._store.update(RECOMMENDATION, rec.id, rec.model_dump(mode="json"), expect=PROPOSED)
        await self._bus.publish(DomainEvent("RECOMMENDATION_CONFIRMED", {
            "recommendation_id": rec.id, "selections": confirmation.selections,
            "portfolio_check": {"outcome": r03p.outcome, "detail": r03p.detail}}, session_id=rec.session_id,
            actor=advisor_id))
        return rec
