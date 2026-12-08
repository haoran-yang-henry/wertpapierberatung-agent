"""Profiling (F01): Kundenprofil, Datenvalidierung V-01…V-04, Risikoprofilierung und Profilextraktion.

Das LLM liefert nur Vorschläge (ExtractedField). Ob ein Vorschlag belegt ist, ob er dem Profil
widerspricht und wie er angewendet wird, entscheidet ausschließlich dieser Code – und am Ende der Berater.
"""

from __future__ import annotations

import calendar
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from advisory.shared.kernel import (
    INVESTMENT_OBJECTIVES,
    KNOWLEDGE_CATEGORIES,
    InvariantViolation,
    Money,
    Pct,
    PolicyViolation,
    RiskClass,
    D,
    fmt_eur,
    fmt_num,
    new_id,
    normalize_text,
    sha256_hex,
    to_jsonable,
    utcnow,
)

ClientCategory = Literal["Privatkunde", "Professioneller Kunde"]
KnowledgeLevel = Literal["Basis", "Erweitert", "Experte"]


# =========================================================================== Profil


class SustainabilityPreference(BaseModel):
    model_config = ConfigDict(frozen=True)

    has_preference: bool
    min_share_pct: Pct | None = None


class ClientProfile(BaseModel):
    """Unveränderliche Profilversion. Änderungen erzeugen immer eine neue Version."""

    model_config = ConfigDict(frozen=True)

    client_id: str
    version: int
    client_category: ClientCategory | None = None
    risk_class: RiskClass | None = None
    horizon_years: int | None = None
    loss_capacity_eur: Money | None = None
    knowledge: dict[str, bool] = {}
    knowledge_level: str | None = None
    objectives: list[str] = []
    sustainability_pref: SustainabilityPreference | None = None
    risk_answers: dict[str, int] | None = None
    confirmed_at: date | None = None
    source: Literal["CRM", "ADVISOR_CONFIRMED"] = "CRM"
    confirmed_by: str | None = None
    based_on_extraction: str | None = None
    remarks: list[str] = []
    created_at: datetime = Field(default_factory=utcnow)

    @property
    def profile_id(self) -> str:
        return f"{self.client_id}:v{self.version}"


class ProfileEdit(BaseModel):
    """Manuelle Änderung durch den Berater. Zielmarkt-Merkmale (Kundengattung, Kenntnisstufe, Anlageziele,
    Kenntnisse) nur aus dem gemeinsamen Vokabular – sonst scheitert R-04/R-05 an einer Schreibweise."""

    model_config = ConfigDict(extra="forbid")

    base_version: int = Field(ge=1)
    client_category: ClientCategory | None = None
    risk_class: RiskClass | None = None
    horizon_years: int | None = Field(default=None, ge=1, le=40)
    loss_capacity_eur: Money | None = Field(default=None, ge=0, decimal_places=2)
    objectives: list[str] | None = None
    knowledge: dict[str, bool] | None = None
    knowledge_level: KnowledgeLevel | None = None
    sustainability_min_pct: Pct | None = Field(default=None, ge=0, le=100, decimal_places=2)
    reviewed_extractions: list[str] = Field(default_factory=list)

    @field_validator("objectives")
    @classmethod
    def _known_objectives(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        if unknown := [o for o in value if o not in INVESTMENT_OBJECTIVES]:
            raise ValueError(f"Unbekanntes Anlageziel: {', '.join(unknown)}. Zulässig: {', '.join(INVESTMENT_OBJECTIVES)}")
        return list(dict.fromkeys(value))

    @field_validator("knowledge")
    @classmethod
    def _known_categories(cls, value: dict[str, bool] | None) -> dict[str, bool] | None:
        if value is not None and (unknown := [k for k in value if k not in KNOWLEDGE_CATEGORIES]):
            raise ValueError(f"Unbekannte Produktkategorie: {', '.join(unknown)}. Zulässig: {', '.join(KNOWLEDGE_CATEGORIES)}")
        return value


# =========================================================================== Risikoprofilierung


class RiskQuestion(BaseModel):
    label: str
    options: list[str]


class RiskBand(BaseModel):
    max: int
    risk_class: RiskClass


class RiskScoringScheme(BaseModel):
    scheme_version: str
    status: str
    questions: dict[str, RiskQuestion]
    bands: list[RiskBand]


class RiskScore(BaseModel):
    scheme_version: str
    total: int
    risk_class: RiskClass
    per_question: dict[str, int]


def score_risk(answers: dict[str, int], scheme: RiskScoringScheme) -> RiskScore:
    missing = sorted(set(scheme.questions) - set(answers))
    unknown = sorted(set(answers) - set(scheme.questions))
    if missing or unknown:
        raise PolicyViolation("Fragebogen unvollständig oder unbekannte Fragen", missing=missing, unknown=unknown)
    for q, v in answers.items():
        if not 0 <= v < len(scheme.questions[q].options):
            raise PolicyViolation(f"Antwort {q}={v} außerhalb des Wertebereichs", question=q)
    total = sum(answers.values())
    risk_class = next(b.risk_class for b in scheme.bands if total <= b.max)
    return RiskScore(scheme_version=scheme.scheme_version, total=total, risk_class=risk_class,
                     per_question=dict(sorted(answers.items())))


# =========================================================================== Validierung V-01…V-04

Severity = Literal["OK", "WARN", "ERROR"]
ProfileStatus = Literal["VALID", "VALID_WITH_WARNINGS", "INVALID"]
_REQUIRED = {
    "client_category": "Kundenkategorie",
    "risk_class": "Risikoklasse",
    "horizon_years": "Anlagehorizont",
    "loss_capacity_eur": "Verlusttragfähigkeit",
    "knowledge": "Kenntnisse",
    "knowledge_level": "Kenntnisstufe",
    "objectives": "Anlageziele",
    "sustainability_pref": "Nachhaltigkeitspräferenz",
}


class ValidationFinding(BaseModel):
    check_id: str
    name: str
    severity: Severity
    message: str


class ValidationReport(BaseModel):
    status: ProfileStatus
    client_id: str
    profile_version: int
    as_of: date
    findings: list[ValidationFinding]


def months_before(d: date, months: int) -> date:
    y, m = divmod(d.year * 12 + d.month - 1 - months, 12)
    m += 1
    return date(y, m, min(d.day, calendar.monthrange(y, m)[1]))


def validate_profile(profile: ClientProfile, as_of: date, *, open_conflicts: list[str] | None = None,
                     scheme: RiskScoringScheme | None = None) -> ValidationReport:
    f: list[ValidationFinding] = []

    missing = [label for attr, label in _REQUIRED.items() if getattr(profile, attr) in (None, [], {})]
    f.append(ValidationFinding(check_id="V-01", name="Vollständigkeit", severity="ERROR" if missing else "OK",
                               message=f"Fehlende Angaben: {', '.join(missing)}" if missing else "Alle Pflichtangaben vorhanden"))

    cutoff = months_before(as_of, 24)
    if profile.confirmed_at is None:
        f.append(ValidationFinding(check_id="V-02", name="Aktualität", severity="ERROR", message="Kein Bestätigungsdatum"))
    elif profile.confirmed_at < cutoff:
        f.append(ValidationFinding(check_id="V-02", name="Aktualität", severity="ERROR",
                                   message=f"Bestätigt am {profile.confirmed_at:%d.%m.%Y} – älter als 24 Monate "
                                           f"(Stichtag {as_of:%d.%m.%Y}: Bestätigung ab {cutoff:%d.%m.%Y} nötig)"))
    else:
        f.append(ValidationFinding(check_id="V-02", name="Aktualität", severity="OK",
                                   message=f"Bestätigt am {profile.confirmed_at:%d.%m.%Y}"))

    warns: list[str] = []
    if profile.horizon_years is not None and not 1 <= profile.horizon_years <= 40:
        warns.append(f"Anlagehorizont {profile.horizon_years} J. außerhalb 1–40")
    if profile.loss_capacity_eur is not None and profile.loss_capacity_eur < 0:
        warns.append("Verlusttragfähigkeit negativ")
    if scheme and profile.risk_answers and profile.risk_class:
        try:
            score = score_risk(profile.risk_answers, scheme)
            if score.risk_class != profile.risk_class:
                warns.append(f"Fragebogen ergibt {score.risk_class} ({score.total} Punkte), Profil führt {profile.risk_class}")
        except PolicyViolation:
            warns.append("Fragebogen unvollständig")
    f.append(ValidationFinding(check_id="V-03", name="Plausibilität", severity="WARN" if warns else "OK",
                               message="; ".join(warns) if warns else "Angaben plausibel, Fragebogen konsistent"))

    conflicts = open_conflicts or []
    f.append(ValidationFinding(check_id="V-04", name="Konsistenz", severity="ERROR" if conflicts else "OK",
                               message=f"Offene Widersprüche: {', '.join(conflicts)}" if conflicts else "Keine offenen Widersprüche"))

    sev = {x.severity for x in f}
    status: ProfileStatus = "INVALID" if "ERROR" in sev else "VALID_WITH_WARNINGS" if "WARN" in sev else "VALID"
    return ValidationReport(status=status, client_id=profile.client_id, profile_version=profile.version, as_of=as_of, findings=f)


# =========================================================================== Profilextraktion

ExtractField = Literal["planned_amount_eur", "objectives", "horizon_years", "loss_capacity_eur",
                       "sustainability_min_share_pct", "knowledge", "risk_attitude"]
ChangeStatus = Literal["CONFIRMS", "NEW", "CHANGE", "CONFLICT", "REJECTED_NO_EVIDENCE", "UNPARSEABLE"]
DECISION_REQUIRED: frozenset[str] = frozenset({"NEW", "CHANGE", "CONFLICT"})

FIELD_LABELS = {
    "planned_amount_eur": "Anlagebetrag",
    "objectives": "Anlageziele",
    "horizon_years": "Anlagehorizont",
    "loss_capacity_eur": "Verlusttragfähigkeit",
    "sustainability_min_share_pct": "Nachhaltigkeitspräferenz (Mindestanteil)",
    "knowledge": "Kenntnisse und Erfahrungen",
    "risk_attitude": "Risikobereitschaft",
}
# Schlüsselwort → Anlageziel aus dem gemeinsamen Vokabular (INVESTMENT_OBJECTIVES). „rente“ fehlt bewusst: „Renten“ heißt
# auch Anleihen.
_OBJECTIVE_VOCAB = {"vermögensaufbau": "Vermögensaufbau", "wachstum": "Vermögensaufbau", "kapitalerhalt": "Kapitalerhalt",
                    "werterhalt": "Kapitalerhalt", "altersvorsorge": "Altersvorsorge", "ruhestand": "Altersvorsorge",
                    "ertrag": "Ertrag", "erträge": "Ertrag", "einkommen": "Ertrag", "ausschüttung": "Ertrag"}
_KNOWLEDGE_VOCAB = {"fonds": "Fonds", "etf": "ETF", "etfs": "ETF", "anleihen": "Anleihen", "aktien": "Aktien",
                    "derivate": "Derivate", "derivaten": "Derivate", "zertifikate": "Zertifikate"}
_RISK_ATTITUDE = [("deutlich nachkaufen", 4), ("teilweise verkaufen", 1), ("alles verkaufen", 0), ("nachkaufen", 3),
                  ("aussitzen", 2), ("halten", 2), ("verkaufen", 0)]


class ExtractedField(BaseModel):
    """Vorschlag des LLM (oder eines Regex-Fallbacks). Wird nie ungeprüft übernommen."""

    field: ExtractField
    value: str
    evidence_quote: str
    paragraph: int | None = None
    confidence: float | None = None


class FieldDecision(BaseModel):
    change_id: str
    action: Literal["ACCEPT", "REJECT", "EDIT"]
    value: str | None = None
    comment: str | None = None


class FieldChange(BaseModel):
    change_id: str
    field: ExtractField
    label: str
    proposed_value: str
    parsed_value: Any = None
    current_value: Any = None
    evidence_quote: str
    paragraph: int | None = None
    confidence: float | None = None
    status: ChangeStatus
    reason: str
    decision: FieldDecision | None = None

    @property
    def needs_decision(self) -> bool:
        return self.status in DECISION_REQUIRED


class ProfileExtraction(BaseModel):
    """Aggregat: Ergebnis einer Notizauswertung, wartet auf die Entscheidung des Beraters."""

    id: str
    client_id: str
    session_id: str | None = None
    base_version: int
    status: Literal["PENDING_REVIEW", "APPLIED", "SUPERSEDED"] = "PENDING_REVIEW"
    note: str
    note_hash: str
    changes: list[FieldChange]
    not_mentioned: list[str] = []
    extracted_by: dict[str, Any] = {}
    created_at: datetime = Field(default_factory=utcnow)
    decided_at: datetime | None = None
    decided_by: str | None = None
    resulting_version: int | None = None

    @property
    def pending(self) -> list[FieldChange]:
        return [c for c in self.changes if c.needs_decision]

    @property
    def open_conflicts(self) -> list[str]:
        if self.status != "PENDING_REVIEW":
            return []
        return [f"{c.label} ({self.id})" for c in self.changes if c.status == "CONFLICT"]


# --------------------------------------------------------------------------- Parser


def parse_amount(text: str) -> Decimal | None:
    m = re.search(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?|\d+(?:,\d+)?", text.replace(" ", " "))
    if not m:
        return None
    raw = m.group(0)
    raw = raw.replace(".", "").replace(",", ".") if re.fullmatch(r"\d{1,3}(?:\.\d{3})+(?:,\d+)?", raw) else raw.replace(",", ".")
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return None
    if re.search(r"\d\s*(tsd|tausend|k)\b", text.lower()):
        value *= 1000
    return value


def parse_years(text: str) -> dict[str, int] | None:
    nums = [int(n) for n in re.findall(r"\d+", text)]
    return {"min": min(nums), "max": max(nums)} if nums else None


def parse_objectives(text: str) -> list[str] | None:
    """Nur Ziele aus dem Vokabular: R-05 vergleicht wörtlich mit dem Zielmarkt. Ist ein Teil nicht zuordenbar, ist der
    ganze Wert unlesbar – Freitext wie „Ruhestandsplanung für die Enkel“ gelangt nicht ungeprüft ins Profil."""
    out: list[str] = []
    for part in re.split(r"[,;/]|\bund\b", text):
        key = normalize_text(part)
        if not key:
            continue
        label = next((v for k, v in _OBJECTIVE_VOCAB.items() if k in key), None)
        if label is None:
            return None
        if label not in out:
            out.append(label)
    return out or None


def parse_knowledge(text: str) -> dict[str, bool] | None:
    out: dict[str, bool] = {}
    for part in re.split(r"[,;]", text):
        p = normalize_text(part)
        negative = bool(re.search(r"\b(nein|keine?|ohne)\b", p))
        for word in re.findall(r"[a-zäöüß]+", p):
            if word in _KNOWLEDGE_VOCAB:
                out[_KNOWLEDGE_VOCAB[word]] = not negative
    return out or None


def parse_risk_attitude(text: str) -> int | None:
    t = normalize_text(text)
    return next((level for phrase, level in _RISK_ATTITUDE if phrase in t), None)


# --------------------------------------------------------------------------- Abgleich mit dem Profil


def _paragraphs(note: str) -> list[str]:
    return [p for p in re.split(r"\n\s*\n", note.strip()) if p.strip()]


def _locate(quote: str, note: str) -> int | None:
    q = normalize_text(quote)
    for i, p in enumerate(_paragraphs(note), start=1):
        if q in normalize_text(p):
            return i
    return None


def assess_field(field: ExtractedField, profile: ClientProfile, planned_amount: Decimal | None,
                 scheme: RiskScoringScheme) -> tuple[ChangeStatus, Any, Any, str]:
    """Liefert (Status, geparster Wert, aktueller Wert, Begründung) – rein deterministisch."""
    v = field.value
    if field.field == "horizon_years":
        parsed, cur = parse_years(v), profile.horizon_years
        if parsed is None:
            return "UNPARSEABLE", None, cur, "Kein Zeitraum in Jahren erkennbar"
        if cur is None:
            return "NEW", parsed, cur, "Im Profil kein Anlagehorizont erfasst"
        if parsed["max"] < cur:
            return ("CONFLICT", parsed, cur,
                    f"Liquiditätsbedarf in {v} J. liegt vor dem dokumentierten Anlagehorizont von {cur} J.")
        if parsed["min"] == parsed["max"] == cur:
            return "CONFIRMS", parsed, cur, "Entspricht dem Profil"
        return "CHANGE", parsed, cur, f"Notiz nennt {v} J., Profil {cur} J."

    if field.field in ("loss_capacity_eur", "planned_amount_eur"):
        amount = parse_amount(v)
        cur = profile.loss_capacity_eur if field.field == "loss_capacity_eur" else planned_amount
        if amount is None:
            return "UNPARSEABLE", None, cur, "Kein Betrag erkennbar"
        if cur is None:
            return "NEW", amount, cur, "Bisher nicht erfasst"
        if amount == cur:
            return "CONFIRMS", amount, cur, "Entspricht dem erfassten Wert"
        return "CHANGE", amount, cur, f"Notiz nennt {fmt_eur(amount)}, erfasst sind {fmt_eur(cur)}"

    if field.field == "objectives":
        parsed_obj, cur_obj = parse_objectives(v), list(profile.objectives)
        if not parsed_obj:
            return "UNPARSEABLE", None, cur_obj, f"Kein Anlageziel aus dem Vokabular erkennbar ({', '.join(INVESTMENT_OBJECTIVES)})"
        if not cur_obj:
            return "NEW", parsed_obj, cur_obj, "Im Profil kein Anlageziel erfasst"
        if set(parsed_obj) <= set(cur_obj):
            return "CONFIRMS", parsed_obj, cur_obj, "Entspricht dem Profil"
        return "CHANGE", parsed_obj, cur_obj, f"Zusätzliches Ziel: {', '.join(sorted(set(parsed_obj) - set(cur_obj)))}"

    if field.field == "sustainability_min_share_pct":
        pct = parse_amount(v)
        pref = profile.sustainability_pref
        cur_pct = pref.min_share_pct if pref and pref.has_preference else None
        if pct is None:
            return "UNPARSEABLE", None, cur_pct, "Kein Prozentwert erkennbar"
        if cur_pct is None:
            return "NEW", pct, cur_pct, "Bisher keine Nachhaltigkeitspräferenz erfasst"
        if pct == cur_pct:
            return "CONFIRMS", pct, cur_pct, "Entspricht dem Profil"
        return "CHANGE", pct, cur_pct, f"Notiz nennt {fmt_num(pct)} %, Profil {fmt_num(cur_pct)} %"

    if field.field == "knowledge":
        parsed_k = parse_knowledge(v)
        if not parsed_k:
            return "UNPARSEABLE", None, profile.knowledge, "Keine Produktkategorie erkennbar"
        cur_k = {k: profile.knowledge.get(k) for k in parsed_k}
        diffs = [k for k, val in parsed_k.items() if k in profile.knowledge and profile.knowledge[k] != val]
        new = [k for k in parsed_k if k not in profile.knowledge]
        if diffs:
            return "CHANGE", parsed_k, cur_k, f"Abweichend: {', '.join(diffs)}"
        if new:
            return "NEW", parsed_k, cur_k, f"Neu: {', '.join(new)}"
        return "CONFIRMS", parsed_k, cur_k, "Entspricht dem Profil"

    if field.field == "risk_attitude":
        level = parse_risk_attitude(v)
        cur_q3 = (profile.risk_answers or {}).get("Q3")
        cur_label = scheme.questions["Q3"].options[cur_q3] if cur_q3 is not None else None
        if level is None:
            return "UNPARSEABLE", None, cur_label, "Reaktion auf Kursverluste nicht eindeutig"
        if cur_q3 is None:
            return "NEW", level, cur_label, "Fragebogen ohne Angabe zur Reaktion auf Verluste"
        if level == cur_q3:
            return "CONFIRMS", level, cur_label, f"Passt zu Risikoklasse {profile.risk_class} (Fragebogen Q3 „{cur_label}“)"
        return ("CONFLICT", level, cur_label,
                f"Risikobereitschaft laut Notiz („{scheme.questions['Q3'].options[level]}“) weicht vom Fragebogen ab („{cur_label}“)")

    raise PolicyViolation(f"Unbekanntes Feld {field.field}")


QUOTE_MARKS = "\"'„“”‚‘’«»"


def build_extraction(*, client_id: str, session_id: str | None, note: str, profile: ClientProfile,
                     fields: list[ExtractedField], not_mentioned: list[str], extracted_by: dict[str, Any],
                     planned_amount: Decimal | None, scheme: RiskScoringScheme) -> ProfileExtraction:
    changes: list[FieldChange] = []
    for i, ef in enumerate(fields, start=1):
        quote = ef.evidence_quote.strip().strip(QUOTE_MARKS).strip()  # Anführungszeichen am Rand gehören nicht zum Beleg
        quote_ok = len(normalize_text(quote)) >= 8 and normalize_text(quote) in normalize_text(note)
        common = dict(change_id=f"c{i}", field=ef.field, label=FIELD_LABELS[ef.field], proposed_value=ef.value,
                      evidence_quote=quote, confidence=ef.confidence)
        if not quote_ok:
            changes.append(FieldChange(**common, paragraph=ef.paragraph, status="REJECTED_NO_EVIDENCE",
                                       reason="Zitat kommt in der Notiz nicht wörtlich vor – verworfen"))
            continue
        status, parsed, current, reason = assess_field(ef, profile, planned_amount, scheme)
        changes.append(FieldChange(**common, paragraph=_locate(quote, note) or ef.paragraph,
                                   parsed_value=to_jsonable(parsed), current_value=to_jsonable(current),
                                   status=status, reason=reason))
    return ProfileExtraction(id=new_id("ext"), client_id=client_id, session_id=session_id, base_version=profile.version,
                             note=note, note_hash=sha256_hex(note), changes=changes, not_mentioned=not_mentioned,
                             extracted_by=extracted_by)


# --------------------------------------------------------------------------- Anwenden der Beraterentscheidung


class ProfileUpdateResult(BaseModel):
    profile: ClientProfile
    extraction: ProfileExtraction
    planned_amount_eur: Money | None = None  # nur gesetzt, wenn der Berater einen neuen Anlagebetrag übernimmt


def _value_for(change: FieldChange, decision: FieldDecision, scheme: RiskScoringScheme,
               profile: ClientProfile) -> Any:
    if decision.action == "ACCEPT":
        return change.parsed_value
    raw = decision.value or ""
    probe = ExtractedField(field=change.field, value=raw, evidence_quote="(Beraterangabe)")
    status, parsed, _, _ = assess_field(probe, profile, None, scheme)
    if parsed is None:
        raise PolicyViolation(f"Wert „{raw}“ für {change.label} nicht lesbar", change_id=change.change_id)
    return parsed


def apply_decisions(extraction: ProfileExtraction, profile: ClientProfile, decisions: list[FieldDecision],
                    *, advisor_id: str, as_of: date, scheme: RiskScoringScheme) -> ProfileUpdateResult:
    if extraction.status != "PENDING_REVIEW":
        raise InvariantViolation("Extraktion wurde bereits angewendet", extraction_id=extraction.id)
    if profile.version != extraction.base_version:
        raise InvariantViolation("Profil wurde seit der Extraktion geändert – bitte Notiz erneut auswerten",
                                 base_version=extraction.base_version, current_version=profile.version)
    by_id = {d.change_id: d for d in decisions}
    unknown = sorted(set(by_id) - {c.change_id for c in extraction.changes})
    missing = [c.change_id for c in extraction.pending if c.change_id not in by_id]
    if unknown or missing:
        raise InvariantViolation("Entscheidungen unvollständig oder unbekannt", missing=missing, unknown=unknown)

    upd: dict[str, Any] = {}
    remarks = list(profile.remarks)
    knowledge = dict(profile.knowledge)
    answers = dict(profile.risk_answers or {})
    planned: Decimal | None = None
    decided: list[FieldChange] = []
    for c in extraction.changes:
        d = by_id.get(c.change_id)
        if d is None or not c.needs_decision:
            decided.append(c)
            continue
        decided.append(c.model_copy(update={"decision": d}))
        if d.action == "REJECT":
            remarks.append(f"{as_of:%d.%m.%Y} · {c.label}: Vorschlag „{c.proposed_value}“ abgelehnt"
                           + (f" – {d.comment}" if d.comment else ""))
            continue
        value = _value_for(c, d, scheme, profile)
        if c.field == "horizon_years":
            upd["horizon_years"] = int(value["max"])  # Spanne „4–5“ → Obergrenze
        elif c.field == "loss_capacity_eur":
            upd["loss_capacity_eur"] = D(value)
        elif c.field == "planned_amount_eur":
            planned = D(value)
        elif c.field == "objectives":
            upd["objectives"] = list(dict.fromkeys([*profile.objectives, *value]))
        elif c.field == "sustainability_min_share_pct":
            upd["sustainability_pref"] = SustainabilityPreference(has_preference=True, min_share_pct=D(value))
        elif c.field == "knowledge":
            knowledge.update(value)
            upd["knowledge"] = knowledge
        elif c.field == "risk_attitude":
            answers["Q3"] = int(value)
            upd["risk_answers"] = answers
            if len(answers) == len(scheme.questions):
                upd["risk_class"] = score_risk(answers, scheme).risk_class
        remarks.append(f"{as_of:%d.%m.%Y} · {c.label}: „{c.proposed_value}“ übernommen"
                       + (" (geändert)" if d.action == "EDIT" else "") + (f" – {d.comment}" if d.comment else ""))

    # Die Notiz bestätigt nur die entschiedenen Felder. Bestätigungsdatum und -person (V-02) bleiben: Das Gesamtprofil
    # bestätigt der Berater ausdrücklich im Profileditor – sonst würde eine Notiz ein veraltetes Profil „auffrischen“,
    # auch wenn alle Vorschläge abgelehnt wurden.
    new_profile = profile.model_copy(update={
        **upd,
        "version": profile.version + 1,
        "source": "ADVISOR_CONFIRMED",
        "based_on_extraction": extraction.id,
        "remarks": remarks,
        "created_at": utcnow(),
    })
    new_profile = ClientProfile.model_validate(new_profile.model_dump())  # Invarianten erneut prüfen
    applied = extraction.model_copy(update={"status": "APPLIED", "changes": decided, "decided_at": utcnow(),
                                            "decided_by": advisor_id, "resulting_version": new_profile.version})
    return ProfileUpdateResult(profile=new_profile, extraction=applied, planned_amount_eur=planned)
