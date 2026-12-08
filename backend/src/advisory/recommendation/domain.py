"""Recommendation (F03): Ranking geeigneter Produkte, Begründung mit Ausgabe-Guards, Bestätigung der Auswahl.

Invariante: Kandidaten ⊆ SUITABLE (DelVO 2017/565 Art. 54 Abs. 10). Das LLM formuliert nur Absätze;
ob ein Absatz verwendet werden darf, entscheidet ExplanationPolicy (G-01…G-05).
"""

from __future__ import annotations

import re
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, Field

from advisory.catalog.domain import Product
from advisory.shared.kernel import (
    InvariantViolation,
    Money,
    PolicyViolation,
    Score,
    D,
    fmt_eur,
    fmt_num,
    new_id,
    normalize_text,
    q3,
    risk_index,
    utcnow,
)
from advisory.suitability.domain import CriterionResult, SuitabilityAssessment

RISK_NOTICE = ("Risikohinweis: Der Wert einer Anlage kann schwanken; Verluste des eingesetzten Kapitals sind möglich. "
               "Frühere Wertentwicklungen sind kein verlässlicher Indikator für künftige Ergebnisse. "
               "Grundlage der Beratung ist die Geeignetheitserklärung.")
AI_LABEL = "KI-generierter Entwurf · vom Berater zu prüfen"


# =========================================================================== Fit-Score


class FitWeights(BaseModel):
    version: str
    weights: dict[str, float]
    params: dict[str, float]


class FitBreakdown(BaseModel):
    esg: Score
    risk: Score
    cost: Score
    themes: Score
    total: Score
    weights_version: str


def fit_score(product: Product, *, client_risk_class: str, sustainability_min_pct: Decimal | None,
              requested_themes: set[str], weights: FitWeights) -> FitBreakdown:
    p, w = weights.params, {k: D(v) for k, v in weights.weights.items()}
    pref = sustainability_min_pct or Decimal(0)
    share = product.sustainable_share_pct or Decimal(0)
    esg = min(Decimal(1), share / (2 * max(pref, D(p["esg_pref_floor_pct"]))))
    risk = Decimal(1) - D(p["risk_step"]) * (risk_index(client_risk_class) - risk_index(product.risk_class or "E"))
    risk = max(Decimal(0), min(Decimal(1), risk))
    costs = product.ongoing_costs_pct if product.ongoing_costs_pct is not None else D(p["cost_cap_pct"])  # fehlt → Obergrenze
    cost = Decimal(1) - min(Decimal(1), costs / D(p["cost_cap_pct"]))
    if not requested_themes:
        themes = D(p["themes_none_requested"])
    else:
        themes = Decimal(1) if requested_themes & set(product.themes) else Decimal(0)
    total = q3(w["esg"] * esg + w["risk"] * risk + w["cost"] * cost + w["themes"] * themes)
    return FitBreakdown(esg=q3(esg), risk=q3(risk), cost=q3(cost), themes=q3(themes), total=total,
                        weights_version=weights.version)


# =========================================================================== Aggregat


class Candidate(BaseModel):
    rank: int
    product_id: str
    product_name: str
    assessment_id: str
    fit: FitBreakdown
    evidence: list[dict[str, Any]] = []


class ExcludedProduct(BaseModel):
    product_id: str
    product_name: str
    assessment_id: str
    failed_rules: list[CriterionResult]


class ReviewProduct(BaseModel):
    product_id: str
    product_name: str
    assessment_id: str
    unknown_rules: list[CriterionResult]
    reason: str


class ExplanationParagraph(BaseModel):
    product_id: str
    text: str


class Explanation(BaseModel):
    paragraphs: list[ExplanationParagraph]
    text: str
    generated_by: dict[str, Any]
    label: str = AI_LABEL
    accepted_at: datetime = Field(default_factory=utcnow)


class Selection(BaseModel):
    product_id: str
    amount_eur: Money


class Confirmation(BaseModel):
    selections: list[dict[str, Any]]
    recheck_assessment_ids: list[str]
    portfolio_check: CriterionResult
    advisor_id: str
    confirmed_at: datetime = Field(default_factory=utcnow)


class Recommendation(BaseModel):
    id: str
    session_id: str
    client_id: str
    client_label: str
    profile_version: int
    planned_amount_eur: Money | None = None
    status: Literal["PROPOSED", "CONFIRMED"] = "PROPOSED"
    requested_themes: list[str]
    candidates: list[Candidate]
    excluded: list[ExcludedProduct]
    review_required: list[ReviewProduct]
    fit_weights_version: str
    explanation: Explanation | None = None
    rejected_explanations: int = 0
    confirmation: Confirmation | None = None
    created_at: datetime = Field(default_factory=utcnow)

    def candidate(self, product_id: str) -> Candidate:
        for c in self.candidates:
            if c.product_id == product_id:
                return c
        raise InvariantViolation(f"Produkt {product_id} ist kein Kandidat dieser Empfehlung",
                                 candidates=[c.product_id for c in self.candidates])


def build_recommendation(*, session_id: str, client_id: str, client_label: str, profile_version: int,
                         client_risk_class: str, sustainability_min_pct: Decimal | None,
                         planned_amount_eur: Decimal | None, assessments: list[SuitabilityAssessment],
                         products: dict[str, Product], requested_themes: set[str], weights: FitWeights,
                         evidence: dict[str, list[dict[str, Any]]]) -> Recommendation:
    stale = [a.id for a in assessments if a.profile_version != profile_version]
    if stale:
        raise InvariantViolation("Eignungsprüfungen beruhen auf einer älteren Profilversion – bitte neu prüfen",
                                 stale_assessments=stale, current_version=profile_version)
    if len({a.client_id for a in assessments}) > 1 or any(a.client_id != client_id for a in assessments):
        raise InvariantViolation("Eignungsprüfungen gehören zu einem anderen Kunden")

    suitable = [a for a in assessments if a.status == "SUITABLE"]
    scored = sorted(
        ((a, fit_score(products[a.product_id], client_risk_class=client_risk_class,
                       sustainability_min_pct=sustainability_min_pct, requested_themes=requested_themes,
                       weights=weights)) for a in suitable),
        key=lambda x: (-x[1].total, x[0].product_name))
    candidates = [Candidate(rank=i, product_id=a.product_id, product_name=a.product_name, assessment_id=a.id, fit=f,
                            evidence=evidence.get(a.product_id, [])) for i, (a, f) in enumerate(scored, start=1)]
    # Harte Invariante: nur SUITABLE wird Kandidat (Art. 54 Abs. 10)
    assert all(next(a for a in assessments if a.id == c.assessment_id).status == "SUITABLE" for c in candidates)

    excluded = [ExcludedProduct(product_id=a.product_id, product_name=a.product_name, assessment_id=a.id,
                                failed_rules=a.failed_rules) for a in assessments if a.status == "NOT_SUITABLE"]
    review = [ReviewProduct(product_id=a.product_id, product_name=a.product_name, assessment_id=a.id,
                            unknown_rules=a.unknown_rules,
                            reason="; ".join(f"{c.rule_id} {c.criterion}: {c.detail}" for c in a.unknown_rules))
              for a in assessments if a.status == "REVIEW_REQUIRED"]
    return Recommendation(id=new_id("rec"), session_id=session_id, client_id=client_id, client_label=client_label,
                          profile_version=profile_version, planned_amount_eur=planned_amount_eur,
                          requested_themes=sorted(requested_themes), candidates=candidates, excluded=excluded,
                          review_required=review, fit_weights_version=weights.version)


# =========================================================================== Fakten für das LLM


def facts_for(rec: Recommendation, products: dict[str, Product], profile: dict[str, Any],
              assessments: dict[str, SuitabilityAssessment]) -> dict[str, Any]:
    """Fakten-JSON: einzige Quelle für Zahlen und Aussagen der Begründung. Keine Nicht-Kandidaten."""
    pref = profile.get("sustainability_pref") or {}
    cands = []
    for c in rec.candidates:
        p = products[c.product_id]
        a = assessments[c.assessment_id]
        cands.append({
            "rank": c.rank, "product_id": p.id, "product": p.name, "product_type": p.product_type,
            "risk_class": p.risk_class, "sri": p.sri, "holding_years": p.holding_years,
            "sustainable_share_pct": p.sustainable_share_pct, "sfdr_article": p.sfdr_article,
            "ongoing_costs_pct": p.ongoing_costs_pct, "themes": p.themes,
            "fit_score": c.fit.total, "fit_breakdown": {"esg": c.fit.esg, "risiko": c.fit.risk,
                                                        "kosten": c.fit.cost, "themen": c.fit.themes},
            "criteria_count": len(a.criteria),
            "criteria": [{"rule_id": x.rule_id, "criterion": x.criterion, "outcome": x.outcome, "detail": x.detail,
                          "reference": x.reference} for x in a.criteria],
            "evidence": [{"source": e.get("source"), "locator": e.get("locator"), "text": e.get("text")}
                         for e in c.evidence],
        })
    return {
        "client": {"label": rec.client_label, "profile_version": rec.profile_version,
                   "risk_class": profile.get("risk_class"), "horizon_years": profile.get("horizon_years"),
                   "loss_capacity_eur": profile.get("loss_capacity_eur"), "objectives": profile.get("objectives"),
                   "sustainability_min_share_pct": pref.get("min_share_pct") if pref.get("has_preference") else None},
        "planned_amount_eur": rec.planned_amount_eur,
        "requested_themes": rec.requested_themes,
        "candidate_count": len(rec.candidates),
        "excluded_count": len(rec.excluded),
        "review_required_count": len(rec.review_required),
        "candidates": cands,
    }


# =========================================================================== Ausgabe-Guards


FORBIDDEN_PHRASES = ("garantiert", "garantie", "risikolos", "ohne risiko", "sichere rendite", "sicherer gewinn",
                     "kein verlust", "keine verluste", "keinen verlust", "jetzt kaufen", "unbedingt kaufen",
                     "sofort kaufen", "todsicher")
MAX_PARAGRAPH_CHARS = 600
_NUM = re.compile(r"(?<![\w-])(?:\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+(?:[.,]\d+)?)(?![\w])")


class Violation(BaseModel):
    guard: str
    product_id: str | None = None
    message: str


def _parse_number(tok: str) -> Decimal | None:
    try:
        if re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?", tok) and not tok.startswith("0."):
            return Decimal(tok.replace(".", "").replace(",", "."))
        return Decimal(tok.replace(",", "."))
    except InvalidOperation:
        return None


def numbers_in_text(text: str) -> list[tuple[str, Decimal]]:
    cleaned = re.sub(r"\bR-\d{2}P?\b", " ", text)  # Regel-IDs sind keine Zahlenangaben
    out = []
    for m in _NUM.finditer(cleaned):
        v = _parse_number(m.group(0))
        if v is not None:
            out.append((m.group(0), v))
    return out


def _collect_numbers(obj: Any, acc: set[Decimal]) -> None:
    if isinstance(obj, bool) or obj is None:
        return
    if isinstance(obj, (int, float, Decimal)):
        acc.add(D(obj))
    elif isinstance(obj, str):
        for _, v in numbers_in_text(obj):
            acc.add(v)
    elif isinstance(obj, dict):
        for v in obj.values():
            _collect_numbers(v, acc)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _collect_numbers(v, acc)


def allowed_numbers(facts: dict[str, Any]) -> set[Decimal]:
    base: set[Decimal] = set()
    _collect_numbers(facts, base)
    out = set()
    for v in base:
        variants = [v]
        if Decimal(0) < v <= Decimal(1):
            variants.append(v * 100)  # Anteil als Prozent (0,805 → 80,5)
        for x in variants:
            out.add(x.normalize())
            for places in (0, 1, 2):
                out.add(x.quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP).normalize())
    return out


class ExplanationPolicy:
    """G-01 fremde Produkte · G-02 nur belegte Zahlen · G-03 verbotene Formulierungen · G-05 Länge.
    G-04 (Risikohinweis per Vorlage) und G-06 (KI-Kennzeichnung) setzt compose() bzw. die UI um."""

    def __init__(self, pool: list[Product]) -> None:
        self._pool = pool

    def check(self, rec: Recommendation, paragraphs: list[ExplanationParagraph],
              facts: dict[str, Any]) -> list[Violation]:
        v: list[Violation] = []
        cand_ids = [c.product_id for c in rec.candidates]
        given = [p.product_id for p in paragraphs]
        for pid in sorted(set(cand_ids) - set(given)):
            v.append(Violation(guard="G-00", product_id=pid, message="Absatz für Kandidat fehlt"))
        for pid in sorted(set(given) - set(cand_ids)):
            v.append(Violation(guard="G-01", product_id=pid, message="Absatz für ein Produkt, das kein Kandidat ist"))
        allowed = allowed_numbers(facts)
        for para in paragraphs:
            if para.product_id not in cand_ids:
                continue
            norm = normalize_text(para.text)
            # Eigene Bezeichnungen und der eigene Produkttyp nennen kein fremdes Produkt: "Mischfonds" im Absatz von
            # Fonds A (Typ Mischfonds) meint Fonds A, auch wenn "Mischfonds" zugleich Alias von Mischfonds B ist.
            own = next((p for p in self._pool if p.id == para.product_id), None)
            own_terms = {normalize_text(t) for t in (*own.names(), own.product_type)} if own else set()
            for p in self._pool:
                if p.id == para.product_id:
                    continue
                for name in (*p.names(), p.isin):
                    term = normalize_text(name)
                    if term in own_terms:
                        continue
                    if re.search(rf"(?<![\w-]){re.escape(term)}(?![\w-])", norm):
                        v.append(Violation(guard="G-01", product_id=para.product_id,
                                           message=f"Nennt anderes Produkt: {name}"))
                        break
            for tok, num in numbers_in_text(para.text):
                if num.normalize() not in allowed:
                    v.append(Violation(guard="G-02", product_id=para.product_id,
                                       message=f"Zahl „{tok}“ ist in den Fakten nicht belegt"))
            for phrase in FORBIDDEN_PHRASES:
                if re.search(rf"\b{re.escape(phrase)}", norm):
                    v.append(Violation(guard="G-03", product_id=para.product_id,
                                       message=f"Unzulässige Formulierung: „{phrase}“"))
            if len(para.text) > MAX_PARAGRAPH_CHARS:
                v.append(Violation(guard="G-05", product_id=para.product_id,
                                   message=f"{len(para.text)} Zeichen > {MAX_PARAGRAPH_CHARS}"))
        return v

    def enforce(self, rec: Recommendation, paragraphs: list[ExplanationParagraph], facts: dict[str, Any]) -> None:
        violations = self.check(rec, paragraphs, facts)
        if violations:
            raise PolicyViolation("Begründung verletzt Ausgabe-Guards",
                                  violations=[x.model_dump() for x in violations])


# =========================================================================== Vorlagen (deterministisch)


def template_paragraphs(rec: Recommendation, products: dict[str, Product],
                        assessments: dict[str, SuitabilityAssessment]) -> list[ExplanationParagraph]:
    out = []
    for c in rec.candidates:
        p = products[c.product_id]
        a = assessments[c.assessment_id]
        detail = {x.rule_id: x.detail for x in a.criteria}
        parts = [f"{p.name} erfüllt alle {len(a.criteria)} Kriterien der Geeignetheitsprüfung.",
                 f"Risikoklasse {detail.get('R-01', '')}, Mindesthaltedauer {detail.get('R-02', '')}"
                 + (f", nachhaltiger Anteil {detail['R-07']}" if "R-07" in detail and "%" in detail["R-07"] else "") + ".",
                 f"Fit-Score {fmt_num(c.fit.total.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP), 2)}"
                 f" (ESG {fmt_num(c.fit.esg, 2)} · Risiko {fmt_num(c.fit.risk, 2)} · Kosten {fmt_num(c.fit.cost, 2)}"
                 f" · Themen {fmt_num(c.fit.themes, 2)}), laufende Kosten {fmt_num(p.ongoing_costs_pct or 0, 2)} % p. a."]
        out.append(ExplanationParagraph(product_id=p.id, text=" ".join(parts)))
    return out


def compose(rec: Recommendation, paragraphs: list[ExplanationParagraph]) -> str:
    """Rahmen per Vorlage (Titel, Ausschlüsse, Prüffälle, Risikohinweis G-04); Absätze vom LLM oder der Vorlage."""
    by_id = {p.product_id: p.text for p in paragraphs}
    head = f"Empfehlung für {rec.client_label} · Profil v{rec.profile_version}"
    if rec.planned_amount_eur:
        head += f" · Anlagebetrag {fmt_eur(rec.planned_amount_eur)}"
    lines = [head, ""]
    if not rec.candidates:
        lines.append("Keines der geprüften Produkte ist geeignet – es wird keine Empfehlung ausgesprochen "
                     "(DelVO 2017/565 Art. 54 Abs. 10).")
    for c in rec.candidates:
        lines += [f"{c.rank}. {c.product_name} (Fit {fmt_num(c.fit.total.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP), 2)})",
                  by_id.get(c.product_id, ""), ""]
    for e in rec.excluded:
        reasons = "; ".join(f"{r.rule_id} {r.criterion} ({r.detail})" for r in e.failed_rules)
        lines.append(f"Nicht geeignet: {e.product_name} – {reasons}.")
    for r in rec.review_required:
        lines.append(f"Manuelle Prüfung erforderlich: {r.product_name} – {r.reason}.")
    lines += ["", RISK_NOTICE]
    return "\n".join(lines).strip()


# =========================================================================== Bestätigung


def validate_selection(rec: Recommendation, selections: list[Selection]) -> None:
    if rec.status != "PROPOSED":
        raise InvariantViolation("Empfehlung ist bereits bestätigt", recommendation_id=rec.id)
    if rec.explanation is None:
        raise InvariantViolation("Begründung fehlt – ohne Begründung keine Bestätigung (MiFID II Art. 25 Abs. 6)")
    if not selections:
        raise InvariantViolation("Keine Auswahl angegeben")
    ids = [s.product_id for s in selections]
    if len(ids) != len(set(ids)):
        raise InvariantViolation("Produkt mehrfach ausgewählt")
    for s in selections:
        rec.candidate(s.product_id)  # wirft, wenn kein Kandidat
        if s.amount_eur <= 0:
            raise InvariantViolation("Betrag muss positiv sein", product_id=s.product_id)
