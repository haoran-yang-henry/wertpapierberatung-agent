from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header
from pydantic import BaseModel, Field

from advisory.container import Container
from advisory.deps import container
from advisory.knowledge.domain import KnowledgeChunk
from advisory.shared.kernel import DomainError

router = APIRouter(tags=["Knowledge"])
C = Annotated[Container, Depends(container)]


class KnowledgeDocumentsIn(BaseModel):
    chunks: list[KnowledgeChunk] = Field(min_length=1, max_length=500)


def require_document_admin(c: C, authorization: Annotated[str | None, Header()] = None) -> None:
    if c.settings.app_env == "prod" or authorization != "Bearer dev-B-001":
        raise DocumentsForbidden("Dokumentenverwaltung ist nur für die lokale Demo freigegeben")


class DocumentsForbidden(DomainError):
    status, code, title = 403, "documents-forbidden", "Verboten"


@router.get("/knowledge/documents", dependencies=[Depends(require_document_admin)])
async def list_documents(c: C) -> list[dict[str, Any]]:
    return c.knowledge.documents()


@router.post("/knowledge/documents", status_code=201, dependencies=[Depends(require_document_admin)])
async def ingest_documents(body: KnowledgeDocumentsIn, c: C) -> list[dict[str, Any]]:
    return await c.knowledge.ingest(body.chunks)
