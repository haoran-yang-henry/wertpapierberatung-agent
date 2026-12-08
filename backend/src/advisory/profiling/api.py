from __future__ import annotations

from typing import Annotated, Any, get_args

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from advisory.container import Container
from advisory.deps import container
from advisory.profiling.domain import (
    ClientCategory,
    ClientProfile,
    ExtractedField,
    FieldDecision,
    ProfileEdit,
    ProfileExtraction,
    RiskScore,
    ValidationReport,
    score_risk,
)
from advisory.shared.kernel import INVESTMENT_OBJECTIVES, KNOWLEDGE_CATEGORIES, KNOWLEDGE_LEVELS, RISK_CLASSES

router = APIRouter(tags=["F01 Kundenanalyse"])
C = Annotated[Container, Depends(container)]


class ProfileView(BaseModel):
    client: dict[str, Any]
    profile: ClientProfile
    validation: ValidationReport


class ExtractionIn(BaseModel):
    client_id: str
    session_id: str | None = None
    note: str
    fields: list[ExtractedField]
    not_mentioned: list[str] = []
    extracted_by: dict[str, Any] = {}


class DecisionIn(BaseModel):
    advisor_id: str | None = None  # optional: maßgeblich ist der Berater der Sitzung, Abweichung → 403
    decisions: list[FieldDecision] = []


class DecisionOut(BaseModel):
    extraction: ProfileExtraction
    profile: ClientProfile
    validation: ValidationReport


class ProfileEditIn(ProfileEdit):
    session_id: str


@router.get("/clients")
async def list_clients(c: C) -> list[dict[str, Any]]:
    return await c.profiling.list_clients()


@router.get("/profiles/options")
async def profile_options() -> dict[str, list[str]]:
    """Auswahlwerte der Profilbearbeitung: dasselbe Vokabular, mit dem R-04/R-05 gegen den Zielmarkt prüfen."""
    return {"client_categories": list(get_args(ClientCategory)), "risk_classes": list(RISK_CLASSES),
            "knowledge_levels": list(KNOWLEDGE_LEVELS), "objectives": list(INVESTMENT_OBJECTIVES),
            "knowledge_categories": list(KNOWLEDGE_CATEGORIES)}


@router.get("/clients/{client_id}/profile", response_model=ProfileView)
async def get_profile(client_id: str, c: C, session_id: str | None = None) -> ProfileView:
    """Aktuelles Profil + Validierung V-01…V-04. Mit session_id wird der Zugriff auditiert."""
    if session_id is not None:
        await c.sessions.get(session_id, client_id=client_id)
    profile, report = await c.profiling.validated(client_id, session_id=session_id, actor="agent" if session_id else "system")
    return ProfileView(client=c.profiling.client(client_id), profile=profile, validation=report)


@router.get("/clients/{client_id}/profile/versions", response_model=list[ClientProfile])
async def profile_versions(client_id: str, c: C) -> list[ClientProfile]:
    return await c.profiling.versions(client_id)


@router.get("/clients/{client_id}/profile/conflicts")
async def profile_conflicts(client_id: str, c: C) -> list[dict[str, Any]]:
    c.profiling.client(client_id)
    return [{"id": item.id, "changes": [{"label": ch.label, "proposed_value": ch.proposed_value, "evidence": ch.evidence_quote}
                                      for ch in item.changes if ch.status == "CONFLICT"]}
            for item in await c.profiling.conflicting_extractions(client_id)]


@router.patch("/clients/{client_id}/profile", response_model=ProfileView)
async def edit_profile(client_id: str, body: ProfileEditIn, c: C) -> ProfileView:
    session = await c.sessions.get(body.session_id, client_id=client_id)
    edit = ProfileEdit.model_validate(body.model_dump(exclude_unset=True, exclude={"session_id"}))
    profile = await c.profiling.edit(client_id, edit, advisor_id=session.advisor_id, session_id=session.id)
    _, validation = await c.profiling.validated(client_id)
    return ProfileView(client=c.profiling.client(client_id), profile=profile, validation=validation)


@router.post("/profiles/validate", response_model=ValidationReport)
async def validate(profile: ClientProfile, c: C) -> ValidationReport:
    return c.profiling.validate(profile)


@router.post("/profiles/risk-score", response_model=RiskScore)
async def risk_score(answers: dict[str, int], c: C) -> RiskScore:
    return score_risk(answers, c.profiling.scheme)


@router.post("/profiles/extractions", response_model=ProfileExtraction, status_code=201)
async def record_extraction(body: ExtractionIn, c: C) -> ProfileExtraction:
    """Nimmt LLM-Vorschläge entgegen; prüft Zitate und gleicht deterministisch mit dem Profil ab."""
    if body.session_id is not None:
        await c.sessions.get(body.session_id, client_id=body.client_id)
    return await c.profiling.record_extraction(client_id=body.client_id, session_id=body.session_id, note=body.note,
                                               fields=body.fields, not_mentioned=body.not_mentioned,
                                               extracted_by=body.extracted_by)


@router.get("/profiles/extractions/{extraction_id}", response_model=ProfileExtraction)
async def get_extraction(extraction_id: str, c: C) -> ProfileExtraction:
    return await c.profiling.extraction(extraction_id)


@router.post("/profiles/extractions/{extraction_id}/decision", response_model=DecisionOut)
async def decide(extraction_id: str, body: DecisionIn, c: C) -> DecisionOut:
    extraction = await c.profiling.extraction(extraction_id)
    advisor_id = await c.sessions.advisor_for(extraction.session_id, body.advisor_id)
    result = await c.profiling.decide(extraction_id, body.decisions, advisor_id)
    if result.planned_amount_eur is not None and result.extraction.session_id:
        await c.sessions.update_planned_amount(result.extraction.session_id, result.planned_amount_eur, advisor_id)
    _, report = await c.profiling.validated(result.profile.client_id)
    return DecisionOut(extraction=result.extraction, profile=result.profile, validation=report)
