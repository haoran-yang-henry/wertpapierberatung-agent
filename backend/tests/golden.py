"""Gemeinsame Testdaten: Demonotiz, erwartete LLM-Extraktion und S2-Ablauf (Spec §2.1, §7.4)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from advisory.container import Container
from advisory.profiling.domain import ExtractedField, FieldDecision

AS_OF = date(2026, 12, 8)
NOTE = """(1) Kunde möchte 50.000 € aus einem fälligen Festgeld langfristig anlegen; Ziel ist Vermögensaufbau.

(2) Nachhaltigkeit ist ihm wichtig: mindestens 30 % sollen in nachhaltige Investitionen fließen.

(3) Zum Zeitrahmen: „Das Geld soll langfristig arbeiten. Einen Teil brauche ich vielleicht in 4–5 Jahren."

(4) Seit Jahren Erfahrung mit Fonds und ETFs, keine mit Derivaten. Schwankungen von 20 % würde er aussitzen."""

GOLDEN_FIELDS = [
    {"field": "planned_amount_eur", "value": "50000", "paragraph": 1,
     "evidence_quote": "Kunde möchte 50.000 € aus einem fälligen Festgeld langfristig anlegen"},
    {"field": "objectives", "value": "Vermögensaufbau", "paragraph": 1, "evidence_quote": "Ziel ist Vermögensaufbau"},
    {"field": "sustainability_min_share_pct", "value": "30", "paragraph": 2,
     "evidence_quote": "mindestens 30 % sollen in nachhaltige Investitionen fließen"},
    {"field": "horizon_years", "value": "4-5", "paragraph": 3,
     "evidence_quote": "Einen Teil brauche ich vielleicht in 4–5 Jahren."},
    {"field": "knowledge", "value": "Fonds: ja, ETF: ja, Derivate: nein", "paragraph": 4,
     "evidence_quote": "Seit Jahren Erfahrung mit Fonds und ETFs, keine mit Derivaten."},
    {"field": "risk_attitude", "value": "halten", "paragraph": 4,
     "evidence_quote": "Schwankungen von 20 % würde er aussitzen."},
]


async def start_session(core: Container, amount: str = "50000") -> str:
    s = await core.sessions.start(client_id="1024", advisor_id="B-001", planned_amount_eur=Decimal(amount))
    return s.id


async def run_s2(core: Container, session_id: str, horizon_action: str = "REJECT", horizon_value: str | None = None):
    """S2: Notiz auswerten → Konflikt Anlagehorizont → Berater entscheidet → Profil v4."""
    ext = await core.profiling.record_extraction(
        client_id="1024", session_id=session_id, note=NOTE,
        fields=[ExtractedField(**f) for f in GOLDEN_FIELDS], not_mentioned=["loss_capacity_eur"],
        extracted_by={"model": "test", "prompt_version": "extraction@1"})
    horizon = next(c for c in ext.changes if c.field == "horizon_years")
    decisions = [FieldDecision(change_id=horizon.change_id, action=horizon_action, value=horizon_value,
                               comment="Kunde bestätigt: Betrag wird 10 Jahre nicht benötigt")]
    return ext, await core.profiling.decide(ext.id, decisions, "B-001")
