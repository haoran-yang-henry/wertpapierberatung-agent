from __future__ import annotations

import pytest

from advisory.profiling.domain import (
    _KNOWLEDGE_VOCAB,
    _OBJECTIVE_VOCAB,
    ExtractedField,
    FieldDecision,
    ProfileEdit,
    parse_objectives,
    score_risk,
    validate_profile,
)
from advisory.shared.kernel import INVESTMENT_OBJECTIVES, KNOWLEDGE_CATEGORIES, Forbidden, InvariantViolation
from advisory.suitability.domain import assess_product
from golden import AS_OF, GOLDEN_FIELDS, NOTE, start_session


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


def test_note_objectives_map_to_the_shared_vocabulary_only():
    """R-05 vergleicht wörtlich: Aus einer Notiz gelangt kein Freitext-Anlageziel ins Profil."""
    assert parse_objectives("Ruhestandsplanung") == ["Altersvorsorge"]
    assert parse_objectives("Wachstum und Werterhalt") == ["Vermögensaufbau", "Kapitalerhalt"]
    assert parse_objectives("Rentenfonds") is None  # „Renten“ = Anleihen, kein Anlageziel
    assert parse_objectives("Vermögensaufbau, Urlaubskasse") is None
    assert set(_OBJECTIVE_VOCAB.values()) <= set(INVESTMENT_OBJECTIVES)
    assert set(_KNOWLEDGE_VOCAB.values()) <= set(KNOWLEDGE_CATEGORIES)


async def test_missing_knowledge_level_blocks_profile_and_leaves_r05_open(core):
    """Ohne Kenntnisstufe ist das Profil unvollständig (V-01); R-05 meldet „fehlt“ statt „nicht geeignet“."""
    profile, _ = await core.profiling.validated("1024")
    incomplete = profile.model_copy(update={"knowledge_level": None})
    v01 = next(f for f in validate_profile(incomplete, AS_OF).findings if f.check_id == "V-01")
    assert v01.severity == "ERROR" and "Kenntnisstufe" in v01.message
    product = core.catalog.get("prd-a").model_dump()
    a = assess_product(ruleset=core.suitability.ruleset, profile=incomplete.model_dump(), product=product,
                       context={"amount_eur": None, "profile_valid": True}, client_id="1024",
                       profile_version=incomplete.version, session_id=None, amount_eur=None, purpose="ASSESSMENT")
    r05 = next(c for c in a.criteria if c.rule_id == "R-05")
    assert (r05.outcome, r05.detail) == ("UNKNOWN", "Kenntnisstufe fehlt im Profil")
    assert a.status == "REVIEW_REQUIRED"


async def test_note_decisions_do_not_reconfirm_an_outdated_profile(core):
    """Eine Notiz bestätigt nur die entschiedenen Felder. V-02 verlangt die Gesamtbestätigung im Profileditor –
    sonst würde ein veraltetes Profil „aufgefrischt“, obwohl alle Vorschläge abgelehnt wurden."""
    session = await core.sessions.start(client_id="2048", advisor_id="B-001", planned_amount_eur=None)
    before, _ = await core.profiling.validated("2048")
    ext = await core.profiling.record_extraction(client_id="2048", session_id=session.id, note=NOTE,
                                                 fields=[ExtractedField(**f) for f in GOLDEN_FIELDS],
                                                 not_mentioned=[], extracted_by={})
    result = await core.profiling.decide(ext.id, [FieldDecision(change_id=c.change_id, action="REJECT")
                                                  for c in ext.pending], "B-001")
    assert result.profile.version == before.version + 1
    assert (result.profile.confirmed_at, result.profile.confirmed_by) == (before.confirmed_at, before.confirmed_by)
    _, report = await core.profiling.validated("2048")
    assert next(f for f in report.findings if f.check_id == "V-02").severity == "ERROR"


async def test_approving_advisor_comes_from_the_session(core):
    session = await core.sessions.start(client_id="1024", advisor_id="B-001", planned_amount_eur=None)
    assert await core.sessions.advisor_for(session.id) == "B-001"
    assert await core.sessions.advisor_for(session.id, "B-001") == "B-001"
    with pytest.raises(Forbidden):
        await core.sessions.advisor_for(session.id, "B-999")
    with pytest.raises(InvariantViolation):
        await core.sessions.advisor_for(None)


def test_seed_profiles_carry_no_test_annotations():
    """Bemerkungen wandern in jede neue Profilversion und ins LLM: Testhinweise gehören in Doku/Tests, nicht in Kundendaten."""
    import json
    from pathlib import Path

    import advisory

    seed = json.loads((Path(advisory.__file__).parent / "data" / "clients.json").read_text(encoding="utf-8"))
    remarks = [r for profile in seed["profiles"] for r in profile.get("remarks") or []]
    assert len(seed["profiles"]) >= 2 and not [r for r in remarks if "test" in r.lower()]
