from __future__ import annotations

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from advisory.container import Container
from advisory.deps import container
from advisory.shared.kernel import Money
from advisory.suitability.domain import AssessmentReview, SuitabilityAssessment

router = APIRouter(tags=["F02 Geeignetheit"])
C = Annotated[Container, Depends(container)]


class AssessmentIn(BaseModel):
    client_id: str
    product_ids: list[str]
    amount_eur: Money | None = None
    session_id: str | None = None
    purpose: str = "RECOMMENDATION"


class SearchIn(BaseModel):
    query: str
    limit: int = Field(default=5, ge=1, le=50)
    as_of: date | None = None


class ReviewIn(BaseModel):
    session_id: str


@router.post("/suitability/assessments", response_model=list[SuitabilityAssessment], status_code=201)
async def assess(body: AssessmentIn, c: C) -> list[SuitabilityAssessment]:
    """Ein Ergebnis je Produkt. 409, wenn das Profil ungültig ist."""
    if body.session_id is not None:
        await c.sessions.get(body.session_id, client_id=body.client_id)
    return await c.suitability.assess(client_id=body.client_id, product_ids=body.product_ids, amount_eur=body.amount_eur,
                                      session_id=body.session_id, purpose=body.purpose)


@router.get("/suitability/assessments", response_model=list[SuitabilityAssessment])
async def session_assessments(session_id: str, c: C) -> list[SuitabilityAssessment]:
    """Prüfungen einer Beratungssitzung in Entstehungsreihenfolge (Lesezugriff, z. B. für den MCP-Server)."""
    await c.sessions.get(session_id)
    return await c.suitability.for_session(session_id)


@router.get("/suitability/assessments/{assessment_id}", response_model=SuitabilityAssessment)
async def get_assessment(assessment_id: str, c: C) -> SuitabilityAssessment:
    return await c.suitability.get(assessment_id)


@router.post("/suitability/assessments/{assessment_id}/review", response_model=AssessmentReview)
async def review_assessment(assessment_id: str, body: ReviewIn, c: C) -> AssessmentReview:
    session = await c.sessions.get(body.session_id)
    return await c.suitability.review(assessment_id, session_id=session.id, client_id=session.client_id,
                                     advisor_id=session.advisor_id)


@router.get("/suitability/rulesets/current")
async def current_ruleset(c: C) -> dict[str, Any]:
    return c.suitability.ruleset.info()


@router.post("/regulations/search")
async def search_regulations(body: SearchIn, c: C) -> list[dict[str, Any]]:
    return await c.knowledge.search_regulations(body.query, body.limit, as_of=body.as_of)


@router.get("/regulations/{locator}")
async def regulation_passage(locator: str, c: C, as_of: date | None = None) -> dict[str, Any]:
    return await c.knowledge.passage(locator, as_of)
