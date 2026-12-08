from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from advisory.shared.kernel import Money, utcnow


class AdvisorySession(BaseModel):
    """Fachliche Beratungssitzung (nicht zu verwechseln mit dem Agent-Thread)."""

    id: str
    client_id: str
    advisor_id: str
    planned_amount_eur: Money | None = None
    status: Literal["OPEN", "CLOSED"] = "OPEN"
    started_at: datetime = Field(default_factory=utcnow)
