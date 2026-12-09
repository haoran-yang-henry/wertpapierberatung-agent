"""Beratungsdokumentation (Documentation Service): deterministisch aus den Datensätzen, druckfertiges HTML, nur lesend."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from decimal import Decimal

from advisory.documentation.domain import SessionRecord, render_documentation
from advisory.recommendation.domain import Selection
from golden import run_s2, start_session

NBSP = " "


async def _advised_session(core) -> str:
    """S2 → Empfehlung (Vorlage) → Auswahl bestätigt; dazu eine freigegebene Einzelprüfung."""
    sid = await start_session(core)
    await run_s2(core, sid)
    assessments = await core.suitability.assess(client_id="1024", product_ids=["prd-a", "prd-b", "prd-c", "prd-d"],
                                                amount_eur=Decimal(50000), session_id=sid)
    rec = await core.recommendations.propose(session_id=sid, client_id="1024",
                                             assessment_ids=[a.id for a in assessments], themes=[])
    await core.recommendations.attach_template(rec.id, reason="LLM nicht verfügbar")
    await core.recommendations.confirm(rec.id, [Selection(product_id="prd-a", amount_eur=Decimal(30000)),
                                                Selection(product_id="prd-b", amount_eur=Decimal(20000))], "B-001")
    [single] = await core.suitability.assess(client_id="1024", product_ids=["prd-c"], amount_eur=Decimal(50000),
                                             session_id=sid, purpose="ASSESSMENT")
    await core.suitability.review(single.id, session_id=sid, client_id="1024", advisor_id="B-001")
    return sid


async def test_documentation_of_an_advised_session(core, api):
    sid = await _advised_session(core)
    before = (await api.get("/api/v1/audit/events", params={"session_id": sid})).json()
    r = await api.get(f"/api/v1/advisory-sessions/{sid}/documentation")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert re.fullmatch(rf'attachment; filename="Beratungsdokumentation_Kunde-1024_\d{{4}}-\d{{2}}-\d{{2}}_{sid}\.html"',
                        r.headers["content-disposition"])
    html = r.text
    for expected in [
        "<h1>Beratungsdokumentation</h1>", "Kunde 1024", "v4 · bestätigt am 15.03.2026 · vom Berater", "10 Jahre",
        "mindestens 30 % nachhaltig", "Nachprüfung der Auswahl", "Einzelprüfung",
        "Technologie-ETF C: R-01 Risikoklasse (D &gt; C); R-07 Nachhaltigkeitspräferenz (10 % &lt; 30 %)",
        "Anleihefonds D: R-05 Zielmarkt: Zielmarktdaten des Emittenten fehlen",
        "Regelbasierte Vorlage (LLM nicht verfügbar)", f"30.000{NBSP}€", f"20.000{NBSP}€",
        "3.000 € + 4.000 € = 7.000 € ≤ 20.000 €",  # R-03P-Detail des Regelwerks
        "Auswahl bestätigt am", "Freigegebene Prüfergebnisse", "Hash-Kette intakt",
        "RECOMMENDATION_CONFIRMED", "SUITABILITY_REVIEWED",
    ]:
        assert expected in html, expected
    assert html.count("Risikohinweis:") == 1  # steht schon in der Begründung, nicht erneut im Fuß
    assert "<script" not in html
    after = (await api.get("/api/v1/audit/events", params={"session_id": sid})).json()
    assert after == before  # nur lesend: kein Audit-Ereignis, keine Änderung


async def test_documentation_of_a_session_without_checks(core, api):
    sid = await start_session(core)
    html = (await api.get(f"/api/v1/advisory-sessions/{sid}/documentation")).text
    for expected in ["Keine Prüfung in dieser Sitzung", "v3 · bestätigt am 15.03.2026 · aus dem CRM", "gültig",
                     "Keine Geeignetheitsprüfung in dieser Sitzung.", "Keine Empfehlung in dieser Sitzung.",
                     "Keine Freigabe des Beraters in dieser Sitzung.", "SESSION_STARTED", "Risikohinweis:"]:
        assert expected in html, expected
    unknown = await api.get("/api/v1/advisory-sessions/ses-unknown/documentation")
    assert unknown.status_code == 404 and unknown.headers["content-type"] == "application/problem+json"


async def test_documentation_escapes_model_and_master_data(core):
    """Texte des Modells und Stammdaten gelangen nur escaped ins Dokument (es wird lokal im Browser geöffnet)."""
    sid = await _advised_session(core)
    [rec] = await core.recommendations.for_session(sid)
    assert rec.explanation is not None
    evil = rec.model_copy(update={"explanation": rec.explanation.model_copy(
        update={"text": '<script>alert(1)</script><img src=x onerror="alert(2)">'})})
    profile = await core.profiling.current("1024")
    doc = render_documentation(SessionRecord(
        session=await core.sessions.get(sid), client_label="Kunde <b>1024</b>", profile=profile,
        current_version=profile.version, validation=None, assessments=[], reviews=[], recommendations=[evil],
        audit_events=[], chain={"valid": False, "broken_at_seq": 7}, as_of=date(2026, 12, 8),
        generated_at=datetime(2026, 12, 9, 11, 0, tzinfo=UTC)))
    assert "<script" not in doc.html and "<img" not in doc.html and "<b>1024" not in doc.html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in doc.html and "Kunde &lt;b&gt;1024&lt;/b&gt;" in doc.html
    assert "Hash-Kette unterbrochen bei Ereignis #7" in doc.html
    assert doc.filename == f"Beratungsdokumentation_Kunde-1024_2026-12-09_{sid}.html"
