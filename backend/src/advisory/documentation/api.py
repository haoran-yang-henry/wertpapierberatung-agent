from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse

from advisory.container import Container
from advisory.deps import container

router = APIRouter(tags=["Dokumentation"])
C = Annotated[Container, Depends(container)]


@router.get("/advisory-sessions/{session_id}/documentation", response_class=HTMLResponse,
            responses={200: {"description": "Beratungsdokumentation als HTML-Datei (Download)",
                             "content": {"text/html": {}}}})
async def session_documentation(session_id: str, c: C) -> HTMLResponse:
    """Beratungsdokumentation der Sitzung: Kundenprofil, Geeignetheitsprüfungen, Empfehlung mit Begründung, Freigaben
    des Beraters und Audit-Trail – deterministisch aus den Datensätzen, druckfertig (im Browser als PDF speicherbar)."""
    doc = await c.documentation.for_session(session_id)
    return HTMLResponse(doc.html, headers={"Content-Disposition": f'attachment; filename="{doc.filename}"'})
