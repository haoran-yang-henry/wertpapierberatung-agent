"""Goldene Fälle aus Spec §5.3 – Kunde 1024, Profil v4, Anlagebetrag 50.000 €."""

from __future__ import annotations

from decimal import Decimal

import pytest

from advisory.recommendation.domain import Selection, fit_score
from golden import run_s2, start_session

GOLDEN = {
    "prd-a": ("SUITABLE", {"R-01": ("PASS", "B ≤ C"), "R-02": ("PASS", "5 J. ≤ 10 J."),
                           "R-03": ("PASS", "Verlustpotenzial 5.000 € ≤ 20.000 €"), "R-04": ("PASS", "Kenntnisse Fonds: ja"),
                           "R-05": ("PASS", None), "R-06": ("PASS", None), "R-07": ("PASS", "60 % ≥ 30 %")}),
    "prd-b": ("SUITABLE", {"R-01": ("PASS", "C ≤ C"), "R-02": ("PASS", "8 J. ≤ 10 J."),
                           "R-03": ("PASS", "Verlustpotenzial 10.000 € ≤ 20.000 €"), "R-04": ("PASS", None),
                           "R-05": ("PASS", None), "R-06": ("PASS", None), "R-07": ("PASS", "35 % ≥ 30 %")}),
    "prd-c": ("NOT_SUITABLE", {"R-01": ("FAIL", "D > C"), "R-02": ("PASS", "10 J. ≤ 10 J."),
                               "R-03": ("PASS", "Verlustpotenzial 17.500 € ≤ 20.000 €"), "R-04": ("PASS", "Kenntnisse ETF: ja"),
                               "R-05": ("PASS", None), "R-06": ("PASS", None), "R-07": ("FAIL", "10 % < 30 %")}),
    "prd-d": ("REVIEW_REQUIRED", {"R-01": ("PASS", "A ≤ C"), "R-02": ("PASS", "3 J. ≤ 10 J."),
                                  "R-03": ("PASS", "Verlustpotenzial 2.500 € ≤ 20.000 €"), "R-04": ("PASS", None),
                                  "R-05": ("UNKNOWN", "Zielmarktdaten des Emittenten fehlen"), "R-06": ("PASS", None),
                                  "R-07": ("PASS", "40 % ≥ 30 %")}),
}


@pytest.mark.parametrize("product_id", sorted(GOLDEN))
async def test_golden_assessment(core, product_id):
    sid = await start_session(core)
    _, upd = await run_s2(core, sid)
    assert upd.profile.version == 4 and upd.profile.horizon_years == 10
    [a] = await core.suitability.assess(client_id="1024", product_ids=[product_id], amount_eur=Decimal(50000),
                                        session_id=sid)
    status, rules = GOLDEN[product_id]
    assert a.status == status
    assert a.profile_version == 4
    by_rule = {c.rule_id: c for c in a.criteria}
    for rule_id, (outcome, detail) in rules.items():
        assert by_rule[rule_id].outcome == outcome, rule_id
        if detail:
            assert by_rule[rule_id].detail == detail, rule_id


async def test_reproducible_input_hash(core):
    sid = await start_session(core)
    await run_s2(core, sid)
    [a1] = await core.suitability.assess(client_id="1024", product_ids=["prd-a"], amount_eur=Decimal(50000), session_id=sid)
    [a2] = await core.suitability.assess(client_id="1024", product_ids=["prd-a"], amount_eur=Decimal(50000), session_id=sid)
    assert a1.id != a2.id and a1.input_hash == a2.input_hash
    assert a1.ruleset_checksum == core.suitability.ruleset.checksum


async def test_v1_horizon_5_makes_b_unsuitable(core):
    sid = await start_session(core)
    _, upd = await run_s2(core, sid, horizon_action="ACCEPT")
    assert upd.profile.horizon_years == 5  # Spanne 4–5 → Obergrenze
    res = {a.product_id: a for a in await core.suitability.assess(
        client_id="1024", product_ids=["prd-a", "prd-b"], amount_eur=Decimal(50000), session_id=sid)}
    assert res["prd-a"].status == "SUITABLE"
    assert res["prd-b"].status == "NOT_SUITABLE"
    assert [c.rule_id for c in res["prd-b"].failed_rules] == ["R-02"]
    assert res["prd-b"].failed_rules[0].detail == "8 J. > 5 J."


async def _recommend(core, sid):
    assessments = await core.suitability.assess(client_id="1024", product_ids=["prd-a", "prd-b", "prd-c", "prd-d"],
                                                amount_eur=Decimal(50000), session_id=sid)
    return await core.recommendations.propose(session_id=sid, client_id="1024",
                                              assessment_ids=[a.id for a in assessments], themes=[])


async def test_recommendation_fit_and_invariant(core):
    sid = await start_session(core)
    await run_s2(core, sid)
    rec = await _recommend(core, sid)
    assert [(c.product_id, str(c.fit.total)) for c in rec.candidates] == [("prd-a", "0.805"), ("prd-b", "0.530")]
    assert [e.product_id for e in rec.excluded] == ["prd-c"]
    assert [r.rule_id for r in rec.excluded[0].failed_rules] == ["R-01", "R-07"]
    assert [r.product_id for r in rec.review_required] == ["prd-d"]
    assert rec.candidates[0].evidence and rec.candidates[0].evidence[0]["product_id"] == "prd-a"


async def test_s5_selection_recheck_and_portfolio(core):
    sid = await start_session(core)
    await run_s2(core, sid)
    rec = await _recommend(core, sid)
    await core.recommendations.attach_template(rec.id)
    done = await core.recommendations.confirm(rec.id, [Selection(product_id="prd-a", amount_eur=Decimal(30000)),
                                                       Selection(product_id="prd-b", amount_eur=Decimal(20000))], "B-001")
    assert done.status == "CONFIRMED"
    assert done.confirmation.portfolio_check.outcome == "PASS"
    assert done.confirmation.portfolio_check.detail == "3.000 € + 4.000 € = 7.000 € ≤ 20.000 €"


async def test_selection_of_non_candidate_is_refused(core):
    from advisory.shared.kernel import InvariantViolation
    sid = await start_session(core)
    await run_s2(core, sid)
    rec = await _recommend(core, sid)
    await core.recommendations.attach_template(rec.id)
    with pytest.raises(InvariantViolation):
        await core.recommendations.confirm(rec.id, [Selection(product_id="prd-c", amount_eur=Decimal(10000))], "B-001")


async def test_stale_assessments_are_refused(core):
    from advisory.shared.kernel import InvariantViolation
    sid = await start_session(core)
    old = await core.suitability.assess(client_id="1024", product_ids=["prd-a"], amount_eur=Decimal(50000), session_id=sid)
    await run_s2(core, sid)  # Profil v3 → v4
    with pytest.raises(InvariantViolation):
        await core.recommendations.propose(session_id=sid, client_id="1024", assessment_ids=[old[0].id], themes=[])


async def test_assessments_from_other_session_or_amount_are_refused(core):
    """F03 nur auf Prüfungen derselben Sitzung und desselben Anlagebetrags (R-03 hängt am Betrag)."""
    from advisory.shared.kernel import InvariantViolation
    sid = await start_session(core)
    other = await start_session(core)
    foreign = await core.suitability.assess(client_id="1024", product_ids=["prd-a"], amount_eur=Decimal(50000),
                                            session_id=other)
    with pytest.raises(InvariantViolation, match="anderen Sitzung"):
        await core.recommendations.propose(session_id=sid, client_id="1024", assessment_ids=[foreign[0].id], themes=[])
    smaller = await core.suitability.assess(client_id="1024", product_ids=["prd-a"], amount_eur=Decimal(10000),
                                            session_id=sid)
    with pytest.raises(InvariantViolation, match="Anlagebetrag"):
        await core.recommendations.propose(session_id=sid, client_id="1024", assessment_ids=[smaller[0].id], themes=[])



async def test_zero_running_costs_score_best_not_worst(core):
    product = core.catalog.get("prd-a").model_copy(update={"ongoing_costs_pct": Decimal(0)})
    fit = fit_score(product, client_risk_class="C", sustainability_min_pct=None, requested_themes=set(),
                    weights=core.recommendations.weights)
    assert fit.cost == Decimal("1.000")
    missing = fit_score(product.model_copy(update={"ongoing_costs_pct": None}), client_risk_class="C",
                        sustainability_min_pct=None, requested_themes=set(), weights=core.recommendations.weights)
    assert missing.cost == Decimal("0.000")


async def test_confirmation_is_attributed_to_the_session_advisor(core, api):
    sid = await start_session(core)
    await run_s2(core, sid)
    rec = await _recommend(core, sid)
    await core.recommendations.attach_template(rec.id)
    url = f"/api/v1/recommendations/{rec.id}/confirm"
    body = {"selections": [{"product_id": "prd-a", "amount_eur": 30000}, {"product_id": "prd-b", "amount_eur": 20000}]}
    assert (await api.post(url, json={**body, "advisor_id": "B-999"})).status_code == 403
    done = await api.post(url, json=body)
    assert done.status_code == 200 and done.json()["confirmation"]["advisor_id"] == "B-001"
    assert (await api.post(url, json=body)).status_code == 409  # bereits bestätigt
