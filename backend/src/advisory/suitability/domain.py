"""Suitability (F02, Core Domain): regelbasierte Geeignetheitsprüfung – ohne LLM.

Der Regelkatalog ist Konfiguration (YAML, von Compliance freigegeben). Operatoren sind in Python
registriert; es gibt kein eval(). Unbekannte Operatoren, Tabellen oder Pfade scheitern beim Laden.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field

from advisory.shared.kernel import Money, D, canonical_json, fmt_num, new_id, sha256_hex, to_jsonable, utcnow

Outcome = Literal["PASS", "FAIL", "UNKNOWN"]
SuitabilityStatus = Literal["SUITABLE", "NOT_SUITABLE", "REVIEW_REQUIRED"]
ROOTS = ("profile", "product", "context")

_MISSING_LABELS = {
    "product.target_market": "Zielmarktdaten des Emittenten fehlen",
    "context.amount_eur": "Anlagebetrag fehlt",
    "product.sustainable_share_pct": "Nachhaltiger Anteil des Produkts fehlt",
    "profile.loss_capacity_eur": "Verlusttragfähigkeit fehlt im Profil",
    "profile.horizon_years": "Anlagehorizont fehlt im Profil",
    "profile.client_category": "Kundengattung fehlt im Profil",
    "profile.knowledge_level": "Kenntnisstufe fehlt im Profil",
    "profile.objectives": "Anlageziele fehlen im Profil",
}
_FLAG_LABELS = {"profile_valid": "Profil gültig", "master_data_complete": "Produktstammdaten vollständig"}


class Missing(Exception):
    def __init__(self, path: str) -> None:
        super().__init__(path)
        self.path = path


# =========================================================================== Regelkatalog


class RuleDef(BaseModel):
    id: str
    criterion: str
    operator: str
    left: Any = None
    right: Any = None
    order: str | None = None
    unit: str | None = None
    label: str | None = None
    applies_if: dict[str, Any] | None = None
    fail_outcome: Literal["FAIL", "UNKNOWN"] = "FAIL"
    reference: str
    locators: list[str] = []


class PortfolioRuleDef(BaseModel):
    id: str
    criterion: str
    description: str
    reference: str
    locators: list[str] = []


class RuleSet(BaseModel):
    id: str
    version: str
    status: str
    approved_by: str
    valid_from: date
    tables: dict[str, Any]
    rules: list[RuleDef]
    portfolio_rules: list[PortfolioRuleDef] = []
    aggregation: dict[str, str]
    checksum: str

    @classmethod
    def from_yaml(cls, text: str, *, allow_draft: bool = False) -> RuleSet:
        raw = yaml.safe_load(text)
        meta = raw["ruleset"]
        if meta["status"] != "APPROVED" and not allow_draft:
            raise ValueError(f"Regelkatalog {meta['id']} {meta['version']} ist nicht freigegeben ({meta['status']})")
        tables = {name: ({str(k): v for k, v in t.items()} if isinstance(t, dict) else list(t))
                  for name, t in raw["tables"].items()}
        rs = cls(**meta, tables=tables, rules=raw["rules"], portfolio_rules=raw.get("portfolio_rules", []),
                 aggregation=raw["aggregation"], checksum=sha256_hex(canonical_json(raw)))
        rs._check()
        return rs

    def _check(self) -> None:
        for r in self.rules:
            if r.operator not in OPERATORS:
                raise ValueError(f"{r.id}: unbekannter Operator {r.operator}")
            if r.order and r.order not in self.tables:
                raise ValueError(f"{r.id}: unbekannte Tabelle {r.order}")
            for expr in (r.left, r.right, *(r.applies_if or {}).values()):
                _check_expr(expr, self.tables, r.id)

    def table(self, name: str) -> Any:
        return self.tables[name]

    def info(self) -> dict[str, Any]:
        return {"id": self.id, "version": self.version, "status": self.status, "approved_by": self.approved_by,
                "valid_from": self.valid_from, "checksum": self.checksum,
                "rules": [r.model_dump() for r in self.rules],
                "portfolio_rules": [r.model_dump() for r in self.portfolio_rules],
                "tables": self.tables, "aggregation": self.aggregation}


def _check_expr(expr: Any, tables: dict[str, Any], rule_id: str) -> None:
    if expr is None or isinstance(expr, (int, float)):
        return
    if isinstance(expr, str):
        if expr.split(".")[0] not in ROOTS:
            raise ValueError(f"{rule_id}: unbekannter Pfad {expr}")
        return
    if isinstance(expr, list):
        for e in expr:
            _check_expr(e, tables, rule_id)
        return
    if isinstance(expr, dict):
        if "mul" in expr:
            return _check_expr(expr["mul"], tables, rule_id)
        if "lookup" in expr:
            if expr["lookup"] not in tables:
                _check_expr(expr["lookup"], tables, rule_id)
            return _check_expr(expr["key"], tables, rule_id)
        if "exists" in expr:
            return _check_expr(expr["exists"], tables, rule_id)
    raise ValueError(f"{rule_id}: unbekannter Ausdruck {expr!r}")


# =========================================================================== Auswertung


def resolve(expr: Any, ctx: dict[str, Any], tables: dict[str, Any]) -> Any:
    if isinstance(expr, str):
        cur: Any = ctx
        for part in expr.split("."):
            if not isinstance(cur, dict) or cur.get(part) is None:
                raise Missing(expr)
            cur = cur[part]
        return cur
    if isinstance(expr, (int, float)):
        return D(expr)
    if isinstance(expr, list):
        return [resolve(e, ctx, tables) for e in expr]
    if "mul" in expr:
        out = Decimal(1)
        for e in expr["mul"]:
            out *= D(resolve(e, ctx, tables))
        return out
    if "lookup" in expr:
        src = expr["lookup"]
        mapping = tables[src] if src in tables else resolve(src, ctx, tables)
        key = str(resolve(expr["key"], ctx, tables))
        if not isinstance(mapping, dict) or mapping.get(key) is None:
            raise Missing(f"{src}[{key}]")
        return mapping[key]
    raise ValueError(f"unbekannter Ausdruck {expr!r}")


def _fmt(v: Any, unit: str | None) -> str:
    s = fmt_num(v) if isinstance(v, (Decimal, int, float)) else str(v)
    return f"{s} {unit}" if unit else s


OpResult = tuple[bool, str, Any, Any]  # (erfüllt, Detail, observed, expected)
Operator = Callable[[RuleDef, dict[str, Any], dict[str, Any]], OpResult]


def _op_lte_ordinal(r: RuleDef, ctx: dict[str, Any], tables: dict[str, Any]) -> OpResult:
    left, right, order = resolve(r.left, ctx, tables), resolve(r.right, ctx, tables), tables[r.order or ""]
    ok = order.index(left) <= order.index(right)
    return ok, f"{left} {'≤' if ok else '>'} {right}", left, right


def _op_compare(sign: str) -> Operator:
    def op(r: RuleDef, ctx: dict[str, Any], tables: dict[str, Any]) -> OpResult:
        left, right = D(resolve(r.left, ctx, tables)), D(resolve(r.right, ctx, tables))
        ok = left <= right if sign == "≤" else left >= right
        shown = sign if ok else {"≤": ">", "≥": "<"}[sign]
        prefix = f"{r.label} " if r.label else ""
        return ok, f"{prefix}{_fmt(left, r.unit)} {shown} {_fmt(right, r.unit)}", left, right
    return op


def _op_is_true(r: RuleDef, ctx: dict[str, Any], tables: dict[str, Any]) -> OpResult:
    value = resolve(r.left, ctx, tables)
    key = resolve(r.left["key"], ctx, tables) if isinstance(r.left, dict) and "key" in r.left else r.criterion
    ok = value is True
    return ok, f"Kenntnisse {key}: {'ja' if ok else 'nein'}", value, True


def _op_all_true(r: RuleDef, ctx: dict[str, Any], tables: dict[str, Any]) -> OpResult:
    flags = {path.split(".")[-1]: resolve(path, ctx, tables) is True for path in r.left}
    ok = all(flags.values())
    detail = " · ".join(f"{_FLAG_LABELS.get(k, k)}: {'ja' if v else 'nein'}" for k, v in flags.items())
    return ok, detail, flags, {k: True for k in flags}


def _op_in_target_market(r: RuleDef, ctx: dict[str, Any], tables: dict[str, Any]) -> OpResult:
    profile, tm = resolve(r.left, ctx, tables), resolve(r.right, ctx, tables)
    levels = tables.get("knowledge_level_order", ["Basis", "Erweitert", "Experte"])
    level = profile.get("knowledge_level")
    category = profile.get("client_category")
    objectives = set(profile.get("objectives") or [])
    # Fehlende Kundenangaben sind offen (UNKNOWN → Prüfung erforderlich), nicht „nicht geeignet“.
    for path, value in (("profile.client_category", category), ("profile.knowledge_level", level),
                        ("profile.objectives", objectives)):
        if not value:
            raise Missing(path)
    negative = objectives & set(tm.get("negative_objectives") or [])
    shown = ", ".join(sorted(objectives))
    # Jede Teilprüfung nennt Kundenwert und Zielmarkt: Der Berater sieht, welche Profilangabe er klären muss.
    checks = [
        (category in tm["client_types"], f"Kundengattung {category} nicht im Zielmarkt"),
        (level in levels and levels.index(level) >= levels.index(tm["knowledge_min"]),
         f"Kenntnisstufe {level} < {tm['knowledge_min']}" if level in levels
         else f"Kenntnisstufe „{level}“ nicht im Vokabular ({', '.join(levels)})"),
        (bool(objectives & set(tm["objectives"])),
         f"Anlageziel {shown} nicht im Zielmarkt ({', '.join(tm['objectives']) or '–'})"),
        (not negative, f"{', '.join(sorted(negative))} im negativen Zielmarkt"),
    ]
    ok = all(passed for passed, _ in checks)
    if ok:
        detail = f"{category} · {level} ≥ {tm['knowledge_min']} · {', '.join(sorted(objectives & set(tm['objectives'])))}"
    else:
        detail = "Nicht erfüllt: " + "; ".join(text for passed, text in checks if not passed)
    return ok, detail, {"client_category": profile.get("client_category"), "knowledge_level": level,
                        "objectives": sorted(objectives)}, tm


OPERATORS: dict[str, Operator] = {
    "lte_ordinal": _op_lte_ordinal,
    "lte": _op_compare("≤"),
    "gte": _op_compare("≥"),
    "is_true": _op_is_true,
    "all_true": _op_all_true,
    "in_target_market": _op_in_target_market,
}


class CriterionResult(BaseModel):
    rule_id: str
    criterion: str
    outcome: Outcome
    detail: str
    observed: Any = None
    expected: Any = None
    reference: str
    locators: list[str] = []


def evaluate_rule(rule: RuleDef, ctx: dict[str, Any], tables: dict[str, Any]) -> CriterionResult:
    base = dict(rule_id=rule.id, criterion=rule.criterion, reference=rule.reference, locators=rule.locators)
    if rule.applies_if and "exists" in rule.applies_if:
        try:
            resolve(rule.applies_if["exists"], ctx, tables)
        except Missing:
            return CriterionResult(**base, outcome="PASS", detail="nicht anwendbar – keine Präferenz erfasst")
    try:
        ok, detail, observed, expected = OPERATORS[rule.operator](rule, ctx, tables)
    except Missing as m:
        return CriterionResult(**base, outcome="UNKNOWN", detail=_MISSING_LABELS.get(m.path, f"Angabe fehlt: {m.path}"))
    outcome: Outcome = "PASS" if ok else rule.fail_outcome
    return CriterionResult(**base, outcome=outcome, detail=detail, observed=to_jsonable(observed),
                           expected=to_jsonable(expected))


def aggregate(results: list[CriterionResult], aggregation: dict[str, str]) -> SuitabilityStatus:
    outcomes = {r.outcome for r in results}
    if "FAIL" in outcomes:
        return aggregation["any_fail"]  # type: ignore[return-value]
    if "UNKNOWN" in outcomes:
        return aggregation["any_unknown"]  # type: ignore[return-value]
    return aggregation["otherwise"]  # type: ignore[return-value]


# =========================================================================== Aggregat


class SuitabilityAssessment(BaseModel):
    """Unveränderliches Prüfergebnis. Eine Nachprüfung erzeugt ein neues Assessment."""

    id: str
    session_id: str | None = None
    client_id: str
    profile_version: int
    product_id: str
    product_name: str
    amount_eur: Money | None = None
    purpose: Literal["RECOMMENDATION", "SELECTION", "ASSESSMENT", "DEMO"] = "RECOMMENDATION"
    status: SuitabilityStatus
    criteria: list[CriterionResult]
    ruleset_id: str
    ruleset_version: str
    ruleset_checksum: str
    input_hash: str
    created_at: datetime = Field(default_factory=utcnow)

    @property
    def failed_rules(self) -> list[CriterionResult]:
        return [c for c in self.criteria if c.outcome == "FAIL"]

    @property
    def unknown_rules(self) -> list[CriterionResult]:
        return [c for c in self.criteria if c.outcome == "UNKNOWN"]


class AssessmentReview(BaseModel):
    assessment_id: str
    advisor_id: str
    status: SuitabilityStatus
    reviewed_at: datetime = Field(default_factory=utcnow)


def assess_product(*, ruleset: RuleSet, profile: dict[str, Any], product: dict[str, Any], context: dict[str, Any],
                   client_id: str, profile_version: int, session_id: str | None,
                   amount_eur: Decimal | None, purpose: str) -> SuitabilityAssessment:
    ctx = {"profile": profile, "product": product, "context": context}
    criteria = [evaluate_rule(r, ctx, ruleset.tables) for r in ruleset.rules]
    input_hash = sha256_hex(canonical_json({"ctx": ctx, "ruleset": ruleset.checksum}))
    return SuitabilityAssessment(
        id=new_id("sa"), session_id=session_id, client_id=client_id, profile_version=profile_version,
        product_id=product["id"], product_name=product["name"], amount_eur=amount_eur, purpose=purpose,  # type: ignore[arg-type]
        status=aggregate(criteria, ruleset.aggregation), criteria=criteria, ruleset_id=ruleset.id,
        ruleset_version=ruleset.version, ruleset_checksum=ruleset.checksum, input_hash=input_hash)


def portfolio_check(ruleset: RuleSet, *, loss_capacity_eur: Decimal | None,
                    positions: list[tuple[str, str, Decimal]]) -> CriterionResult:
    """R-03P: Σ Betrag × Verlustfaktor ≤ Verlusttragfähigkeit. positions = [(Name, Risikoklasse, Betrag)]."""
    rule = ruleset.portfolio_rules[0]
    base = dict(rule_id=rule.id, criterion=rule.criterion, reference=rule.reference, locators=rule.locators)
    if loss_capacity_eur is None:
        return CriterionResult(**base, outcome="UNKNOWN", detail="Verlusttragfähigkeit fehlt im Profil")
    factors = ruleset.table("loss_factor")
    parts = [(name, amount * D(factors[rc])) for name, rc, amount in positions]
    total = sum((p for _, p in parts), Decimal(0))
    ok = total <= loss_capacity_eur
    detail = (" + ".join(f"{fmt_num(p)} €" for _, p in parts)
              + f" = {fmt_num(total)} € {'≤' if ok else '>'} {fmt_num(loss_capacity_eur)} €")
    return CriterionResult(**base, outcome="PASS" if ok else "FAIL", detail=detail,
                           observed=to_jsonable({"total_loss_potential_eur": total, "positions": dict(parts)}),
                           expected=to_jsonable({"loss_capacity_eur": loss_capacity_eur}))
