from __future__ import annotations

from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from advisory.container import Container
from advisory.deps import container
from advisory.recommendation.domain import ExplanationParagraph, Recommendation, Selection

router = APIRouter(tags=["F03 Empfehlung"])
C = Annotated[Container, Depends(container)]


class ProposalIn(BaseModel):
    session_id: str
    client_id: str
    assessment_ids: list[str]
    themes: list[str] = []


class ExplanationIn(BaseModel):
    paragraphs: list[ExplanationParagraph]
    generated_by: dict[str, Any] = {}


class TemplateIn(BaseModel):
    reason: str | None = None


class ConfirmIn(BaseModel):
    advisor_id: str | None = None  # optional: maßgeblich ist der Berater der Sitzung, Abweichung → 403
    selections: list[Selection]


class ProductSearchIn(BaseModel):
    query: str
    product_ids: list[str] | None = None
    limit: int = Field(default=5, ge=1, le=50)
    as_of: date | None = None


@router.post("/recommendations", response_model=Recommendation, status_code=201)
async def propose(body: ProposalIn, c: C) -> Recommendation:
    """Kandidaten = SUITABLE, sortiert nach Fit-Score. 409 bei veralteten Prüfungen oder ungültigem Profil."""
    return await c.recommendations.propose(session_id=body.session_id, client_id=body.client_id,
                                           assessment_ids=body.assessment_ids, themes=body.themes)


@router.get("/recommendations", response_model=list[Recommendation])
async def session_recommendations(session_id: str, c: C) -> list[Recommendation]:
    """Empfehlungen einer Beratungssitzung in Entstehungsreihenfolge (Lesezugriff, z. B. für den MCP-Server)."""
    await c.sessions.get(session_id)
    return await c.recommendations.for_session(session_id)


@router.get("/recommendations/{recommendation_id}", response_model=Recommendation)
async def get_recommendation(recommendation_id: str, c: C) -> Recommendation:
    return await c.recommendations.get(recommendation_id)


@router.get("/recommendations/{recommendation_id}/facts")
async def facts(recommendation_id: str, c: C) -> dict[str, Any]:
    """Fakten-JSON für die LLM-Begründung (enthält keine Nicht-Kandidaten)."""
    return await c.recommendations.facts(recommendation_id)


@router.post("/recommendations/{recommendation_id}/explanation", response_model=Recommendation)
async def attach_explanation(recommendation_id: str, body: ExplanationIn, c: C) -> Recommendation:
    """Prüft die Absätze gegen G-01…G-05. Verstoß → 422 mit Liste der Verstöße."""
    return await c.recommendations.attach_explanation(recommendation_id, body.paragraphs, body.generated_by)


@router.post("/recommendations/{recommendation_id}/explanation/template", response_model=Recommendation)
async def attach_template(recommendation_id: str, body: TemplateIn, c: C) -> Recommendation:
    return await c.recommendations.attach_template(recommendation_id, reason=body.reason)


@router.post("/recommendations/{recommendation_id}/confirm", response_model=Recommendation)
async def confirm(recommendation_id: str, body: ConfirmIn, c: C) -> Recommendation:
    """Nachprüfung je Position mit konkretem Betrag + Portfolioprüfung R-03P."""
    rec = await c.recommendations.get(recommendation_id)
    advisor_id = await c.sessions.advisor_for(rec.session_id, body.advisor_id)
    return await c.recommendations.confirm(recommendation_id, body.selections, advisor_id)


@router.post("/products/search")
async def search_products(body: ProductSearchIn, c: C) -> list[dict[str, Any]]:
    return await c.knowledge.search_products(body.query, product_ids=body.product_ids, limit=body.limit, as_of=body.as_of)
