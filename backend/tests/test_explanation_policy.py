from __future__ import annotations

from decimal import Decimal

from advisory.recommendation.domain import ExplanationParagraph
from golden import run_s2, start_session


async def _rec(core):
    sid = await start_session(core)
    await run_s2(core, sid)
    assessments = await core.suitability.assess(client_id="1024", product_ids=["prd-a", "prd-b", "prd-c", "prd-d"],
                                                amount_eur=Decimal(50000), session_id=sid)
    return await core.recommendations.propose(session_id=sid, client_id="1024",
                                              assessment_ids=[a.id for a in assessments], themes=[])


async def _check(core, rec, a_text, b_text=None):
    facts = await core.recommendations.facts(rec.id)
    paras = [ExplanationParagraph(product_id="prd-a", text=a_text),
             ExplanationParagraph(product_id="prd-b", text=b_text or "Mischfonds B passt zur Risikoklasse C des Kunden.")]
    return {v.guard for v in core.recommendations.policy.check(rec, paras, facts)}


GOOD_A = ("Nachhaltigkeitsfonds A liegt mit Risikoklasse B unter der Risikoklasse C des Kunden und erfüllt mit 60 % "
          "nachhaltigen Investitionen die Mindestquote von 30 %. Die Haltedauer von 5 Jahren passt zum Horizont von "
          "10 Jahren; der Fit-Score beträgt 0,81.")


async def test_facts_contain_no_non_candidates(core):
    rec = await _rec(core)
    facts = await core.recommendations.facts(rec.id)
    text = str(facts)
    assert "Technologie-ETF C" not in text and "Anleihefonds D" not in text
    assert facts["candidate_count"] == 2


async def test_good_paragraph_passes(core):
    assert await _check(core, await _rec(core), GOOD_A) == set()


async def test_g01_other_product(core):
    assert "G-01" in await _check(core, await _rec(core), GOOD_A + " Anders als der Technologie-ETF C.")


async def test_g01_own_product_type_is_not_another_product(core):
    """Fonds A ist ein Mischfonds: "Mischfonds" im eigenen Absatz meint A, auch wenn es Alias von Mischfonds B ist."""
    assert await _check(core, await _rec(core), GOOD_A + " Als Mischfonds streut er über mehrere Anlageklassen.") == set()


async def test_g01_full_name_of_other_product_is_still_blocked(core):
    assert "G-01" in await _check(core, await _rec(core), GOOD_A + " Ähnlich wie Mischfonds B.")
    assert "G-01" in await _check(core, await _rec(core), GOOD_A + " Ähnlich wie Fonds B.")


async def test_g02_unbacked_number(core):
    assert "G-02" in await _check(core, await _rec(core), "Nachhaltigkeitsfonds A erzielte zuletzt 7,5 % Rendite.")


async def test_g03_forbidden_phrase(core):
    assert "G-03" in await _check(core, await _rec(core), "Nachhaltigkeitsfonds A ist garantiert sicher.")


async def test_g05_length(core):
    assert "G-05" in await _check(core, await _rec(core), "Nachhaltigkeitsfonds A passt. " * 30)


async def test_template_passes_own_policy(core):
    rec = await _rec(core)
    rec = await core.recommendations.attach_template(rec.id)
    assert rec.explanation and "Risikohinweis" in rec.explanation.text
    assert "Nicht geeignet: Technologie-ETF C" in rec.explanation.text


async def test_api_rejects_with_422_and_audits(core, api):
    rec = await _rec(core)
    r = await api.post(f"/api/v1/recommendations/{rec.id}/explanation", json={
        "paragraphs": [{"product_id": "prd-a", "text": "Nachhaltigkeitsfonds A ist risikolos."},
                       {"product_id": "prd-b", "text": "Mischfonds B passt."}], "generated_by": {"model": "x"}})
    assert r.status_code == 422 and r.headers["content-type"].startswith("application/problem+json")
    assert {v["guard"] for v in r.json()["violations"]} == {"G-03"}
    events = [e["body"]["event_type"] for e in (await api.get("/api/v1/audit/events")).json()]
    assert "EXPLANATION_REJECTED" in events
