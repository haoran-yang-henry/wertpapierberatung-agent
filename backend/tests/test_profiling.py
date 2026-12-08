from __future__ import annotations

import pytest

from advisory.profiling.domain import ExtractedField, FieldDecision, ProfileEdit, score_risk
from advisory.shared.kernel import InvariantViolation
from golden import GOLDEN_FIELDS, NOTE, start_session


async def test_profile_1024_valid(core):
    profile, report = await core.profiling.validated("1024")
    assert profile.version == 3 and report.status == "VALID"
    assert [f.check_id for f in report.findings] == ["V-01", "V-02", "V-03", "V-04"]


async def test_profile_2048_outdated_is_invalid(core):
    _, report = await core.profiling.validated("2048")
    assert report.status == "INVALID"
    v02 = next(f for f in report.findings if f.check_id == "V-02")
    assert v02.severity == "ERROR" and "24 Monate" in v02.message
    assert v02.message.endswith("(Stichtag 08.12.2026: Bestätigung ab 08.12.2024 nötig)")


async def test_invalid_profile_blocks_assessment(core):
    with pytest.raises(InvariantViolation):
        await core.suitability.assess(client_id="2048", product_ids=["prd-a"], amount_eur=None, session_id=None)


def test_risk_score_1024(core):
    score = score_risk({"Q1": 2, "Q2": 3, "Q3": 2, "Q4": 2, "Q5": 2}, core.profiling.scheme)
    assert (score.total, score.risk_class) == (11, "C")


async def test_extraction_statuses_and_open_conflict(core):
    sid = await start_session(core)
    ext = await core.profiling.record_extraction(
        client_id="1024", session_id=sid, note=NOTE, fields=[ExtractedField(**f) for f in GOLDEN_FIELDS],
        not_mentioned=[], extracted_by={})
    assert {c.field: c.status for c in ext.changes} == {
        "planned_amount_eur": "CONFIRMS", "objectives": "CONFIRMS", "sustainability_min_share_pct": "CONFIRMS",
        "horizon_years": "CONFLICT", "knowledge": "CONFIRMS", "risk_attitude": "CONFIRMS"}
    assert next(c for c in ext.changes if c.field == "horizon_years").paragraph == 3
    _, report = await core.profiling.validated("1024")
    assert report.status == "INVALID"  # V-04: offener Widerspruch blockiert die Beratung
    with pytest.raises(InvariantViolation):
        await core.profiling.decide(ext.id, [], "B-001")  # Konflikt muss entschieden werden


async def test_fabricated_quote_is_rejected(core):
    ext = await core.profiling.record_extraction(
        client_id="1024", session_id=None, note=NOTE, not_mentioned=[], extracted_by={},
        fields=[ExtractedField(field="loss_capacity_eur", value="100000", evidence_quote="Kunde kann 100.000 € verlieren")])
    assert ext.changes[0].status == "REJECTED_NO_EVIDENCE"
    assert ext.pending == []


async def test_quote_marks_around_evidence_are_trimmed(core):
    ext = await core.profiling.record_extraction(
        client_id="1024", session_id=None, note=NOTE, not_mentioned=[], extracted_by={},
        fields=[ExtractedField(field="objectives", value="Vermögensaufbau", evidence_quote=" „Ziel ist Vermögensaufbau.“ ")])
    assert ext.changes[0].evidence_quote == "Ziel ist Vermögensaufbau."
    assert ext.changes[0].status == "CONFIRMS"


async def test_stale_extraction_is_refused(core):
    sid = await start_session(core)
    fields = [ExtractedField(**f) for f in GOLDEN_FIELDS]
    first = await core.profiling.record_extraction(client_id="1024", session_id=sid, note=NOTE, fields=fields,
                                                   not_mentioned=[], extracted_by={})
    second = await core.profiling.record_extraction(client_id="1024", session_id=sid, note=NOTE, fields=fields,
                                                    not_mentioned=[], extracted_by={})
    h1 = next(c for c in first.changes if c.status == "CONFLICT")
    await core.profiling.decide(first.id, [FieldDecision(change_id=h1.change_id, action="REJECT")], "B-001")
    h2 = next(c for c in second.changes if c.status == "CONFLICT")
    with pytest.raises(InvariantViolation):
        await core.profiling.decide(second.id, [FieldDecision(change_id=h2.change_id, action="REJECT")], "B-001")


async def test_manual_edit_resolves_only_reviewed_conflicts(core, api):
    sid = await start_session(core)
    extracts = [await core.profiling.record_extraction(client_id="1024", session_id=sid, note=NOTE,
                fields=[ExtractedField(**GOLDEN_FIELDS[3])], not_mentioned=[], extracted_by={}) for _ in range(2)]
    url = "/api/v1/clients/1024/profile"
    body = {"session_id": sid, "base_version": 3, "horizon_years": 5, "reviewed_extractions": [extracts[0].id]}
    result = await api.patch(url, json=body)
    assert result.status_code == 200 and result.json()["validation"]["status"] == "INVALID"
    assert (await api.patch(url, json=body)).status_code == 409
    result = await api.patch(url, json={**body, "base_version": 4, "reviewed_extractions": [extracts[1].id]})
    assert result.status_code == 200 and result.json()["validation"]["status"] == "VALID"
    assert result.json()["profile"]["horizon_years"] == 5
    events = await core.audit.events(sid)
    assert [row["body"]["actor"] for row in events if row["body"]["event_type"] == "PROFILE_VERSION_CONFIRMED"] == ["B-001", "B-001"]


async def test_target_market_fields_are_edited_from_shared_vocabulary(core, api):
    """Kundengattung, Kenntnisstufe, Anlageziele und Kenntnisse nur aus dem Vokabular, gegen das R-04/R-05 prüfen;
    ein Speichern ohne Änderung bestätigt ein veraltetes Profil (V-02) neu."""
    options = (await api.get("/api/v1/profiles/options")).json()
    assert options["objectives"] == ["Vermögensaufbau", "Altersvorsorge", "Ertrag", "Kapitalerhalt"]
    assert options["client_categories"] == ["Privatkunde", "Professioneller Kunde"]
    session = await core.sessions.start(client_id="2048", advisor_id="B-001", planned_amount_eur=None)
    url = "/api/v1/clients/2048/profile"
    for wrong in ({"objectives": ["Wachstum"]}, {"knowledge_level": "erweitert"}, {"knowledge": {"Krypto": True}},
                  {"client_category": "Kleinanleger"}):
        response = await api.patch(url, json={"session_id": session.id, "base_version": 1, **wrong})
        assert response.status_code == 422, wrong
    same = await api.patch(url, json={"session_id": session.id, "base_version": 1})
    assert same.json()["profile"]["version"] == 2 and same.json()["validation"]["status"] == "VALID"
    edited = await api.patch(url, json={"session_id": session.id, "base_version": 2, "client_category": "Professioneller Kunde",
                                        "knowledge_level": "Erweitert", "objectives": ["Kapitalerhalt", "Vermögensaufbau"]})
    profile = edited.json()["profile"]
    assert (profile["client_category"], profile["knowledge_level"]) == ("Professioneller Kunde", "Erweitert")
    assert profile["objectives"] == ["Kapitalerhalt", "Vermögensaufbau"]


async def test_target_market_finding_names_client_value_and_target_market(core):
    """R-05 sagt, welche Kundenangabe nicht passt – nicht nur, welche Teilprüfung scheitert."""
    session = await core.sessions.start(client_id="2048", advisor_id="B-001", planned_amount_eur=None)
    await core.profiling.edit("2048", ProfileEdit(base_version=1), advisor_id="B-001", session_id=session.id)
    [a, c] = await core.suitability.assess(client_id="2048", product_ids=["prd-a", "prd-c"], amount_eur=None,
                                           session_id=session.id)
    r05 = {x.product_id: next(r for r in x.criteria if r.rule_id == "R-05") for x in (a, c)}
    assert r05["prd-a"].detail == "Nicht erfüllt: Anlageziel Kapitalerhalt nicht im Zielmarkt (Vermögensaufbau, Altersvorsorge)"
    assert r05["prd-c"].detail == ("Nicht erfüllt: Kenntnisstufe Basis < Erweitert; Anlageziel Kapitalerhalt nicht im "
                                   "Zielmarkt (Vermögensaufbau); Kapitalerhalt im negativen Zielmarkt")
