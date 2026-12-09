"""Beratungsdokumentation: eine Sitzung als druckfertiges HTML-Dokument (Datei, im Browser als PDF druckbar).

Deterministisch aus den Datensätzen des Core – Sitzung, Kundenprofil, Geeignetheitsprüfungen, Empfehlung mit Begründung,
Freigaben des Beraters und Audit-Trail. Keine KI: Die Begründung erscheint so, wie sie gespeichert und gekennzeichnet
ist. Das Dokument ist deutsch (formale Beratungsdokumentation), eigenständig (CSS eingebettet, keine Skripte), und
jeder Wert wird escaped – auch Texte des Modells.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, date, datetime, tzinfo
from decimal import Decimal
from html import escape
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from advisory.profiling.domain import ClientProfile, ValidationReport
from advisory.recommendation.domain import RISK_NOTICE, Recommendation
from advisory.sessions.domain import AdvisorySession
from advisory.shared.kernel import fmt_eur, fmt_num
from advisory.suitability.domain import AssessmentReview, SuitabilityAssessment


def _local_zone() -> tuple[tzinfo, str]:
    try:
        return ZoneInfo("Europe/Berlin"), "Europe/Berlin"
    except ZoneInfoNotFoundError:  # ohne Zeitzonendatenbank: UTC, im Dokument so ausgewiesen
        return UTC, "UTC"


LOCAL_TZ, LOCAL_TZ_NAME = _local_zone()

STATUS = {"SUITABLE": "geeignet", "NOT_SUITABLE": "nicht geeignet", "REVIEW_REQUIRED": "Prüfung erforderlich"}
STATUS_CLASS = {"SUITABLE": "ok", "NOT_SUITABLE": "fail", "REVIEW_REQUIRED": "warn"}
OUTCOME = {"PASS": "erfüllt", "FAIL": "nicht erfüllt", "UNKNOWN": "offen"}
OUTCOME_CLASS = {"PASS": "ok", "FAIL": "fail", "UNKNOWN": "warn"}
PURPOSE = {"RECOMMENDATION": "Empfehlung", "SELECTION": "Nachprüfung der Auswahl", "ASSESSMENT": "Einzelprüfung",
           "DEMO": "Demo"}
PROFILE_STATUS = {"VALID": "gültig", "VALID_WITH_WARNINGS": "gültig mit Hinweisen", "INVALID": "ungültig"}
SOURCE = {"CRM": "aus dem CRM", "ADVISOR_CONFIRMED": "vom Berater"}


@dataclass
class SessionRecord:
    """Alles, was das Dokument zeigt – vom Service aus den Kontexten gelesen, hier nur dargestellt."""

    session: AdvisorySession
    client_label: str
    profile: ClientProfile          # die in der Sitzung zugrunde gelegte Version (ohne Prüfung: die aktuelle)
    current_version: int
    validation: ValidationReport | None  # nur, wenn ``profile`` die aktuelle Version ist
    assessments: list[SuitabilityAssessment]
    reviews: list[AssessmentReview]
    recommendations: list[Recommendation]
    audit_events: list[dict[str, Any]]
    chain: dict[str, Any]
    as_of: date
    generated_at: datetime


@dataclass
class DocumentationFile:
    filename: str
    html: str


# --------------------------------------------------------------------------- Formatierung


def _e(value: Any) -> str:
    return escape("–" if value is None or value == "" else str(value))


def _when(value: datetime | str | None) -> str:
    if value is None:
        return "–"
    moment = datetime.fromisoformat(value) if isinstance(value, str) else value
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(LOCAL_TZ).strftime("%d.%m.%Y,\u00a0%H:%M")  # geschützte Leerzeichen: kein Umbruch


def _day(value: date | None) -> str:
    return value.strftime("%d.%m.%Y") if value else "–"


def _eur(value: Decimal | int | float | None) -> str:
    return "offen" if value is None else fmt_eur(value).replace(" ", "\u00a0")


def _badge(text: str, css: str) -> str:
    return f'<span class="{css}">{escape(text)}</span>'


def _table(head: Iterable[str], rows: Iterable[Iterable[str]], css: str = "") -> str:
    """Zellen sind fertiges HTML (vorher escaped)."""
    cls = f' class="{css}"' if css else ""
    header = "".join(f"<th>{escape(h)}</th>" for h in head)
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>" for row in rows)
    return f"<table{cls}><thead><tr>{header}</tr></thead><tbody>{body}</tbody></table>"


def _facts(rows: Iterable[tuple[str, str]]) -> str:
    """Schlüssel-Wert-Tabelle; Werte sind fertiges HTML."""
    return '<table class="facts"><tbody>' + "".join(f"<tr><th>{escape(k)}</th><td>{v}</td></tr>" for k, v in rows) \
        + "</tbody></table>"


def _none(text: str) -> str:
    return f'<p class="muted">{escape(text)}</p>'


# --------------------------------------------------------------------------- Abschnitte


def _state(r: SessionRecord) -> str:
    confirmed = [rec.confirmation for rec in r.recommendations if rec.status == "CONFIRMED" and rec.confirmation]
    if confirmed:
        c = confirmed[-1]
        return f"Auswahl bestätigt am {_when(c.confirmed_at)} durch {c.advisor_id}"
    if r.reviews:
        return f"Prüfergebnis bestätigt am {_when(r.reviews[-1].reviewed_at)} durch {r.reviews[-1].advisor_id}"
    if r.recommendations:
        return "Empfehlung erstellt, Auswahl noch nicht bestätigt"
    if r.assessments:
        return "Geeignetheit geprüft, noch keine Freigabe des Beraters"
    return "Keine Prüfung in dieser Sitzung"


def _header(r: SessionRecord) -> str:
    s = r.session
    return _facts([
        ("Kunde", f"{_e(r.client_label)} <span class=\"muted\">(ID {_e(s.client_id)})</span>"),
        ("Berater", _e(s.advisor_id)),
        ("Sitzung", f"{_e(s.id)} · begonnen am {_e(_when(s.started_at))}"),
        ("Anlagebetrag", _e(_eur(s.planned_amount_eur))),
        ("Stand der Beratung", _e(_state(r))),
        ("Stichtag", _e(_day(r.as_of))),
    ])


def _sustainability(p: ClientProfile) -> str:
    pref = p.sustainability_pref
    if pref is None:
        return "–"
    if not pref.has_preference:
        return "keine"
    return f"mindestens {fmt_num(pref.min_share_pct)} % nachhaltig" if pref.min_share_pct is not None else "ja"


def _profile(r: SessionRecord) -> str:
    p = r.profile
    source = SOURCE.get(p.source, p.source) + (f" ({p.confirmed_by})" if p.confirmed_by else "")
    note = ""
    if p.version != r.current_version:
        note = _none(f"Inzwischen gilt Profil v{r.current_version}; die Prüfungen dieser Sitzung beruhen auf v{p.version}.")
    rows = [
        ("Profilversion", _e(f"v{p.version} · bestätigt am {_day(p.confirmed_at)} · {source}")),
        ("Risikoklasse", _e(p.risk_class)),
        ("Anlagehorizont", _e(f"{p.horizon_years} Jahre" if p.horizon_years is not None else None)),
        ("Verlusttragfähigkeit", _e(_eur(p.loss_capacity_eur) if p.loss_capacity_eur is not None else None)),
        ("Nachhaltigkeitspräferenz", _e(_sustainability(p))),
        ("Kundenkategorie", _e(p.client_category)),
        ("Kenntnisstand", _e(p.knowledge_level)),
        ("Anlageziele", _e(", ".join(p.objectives))),
        ("Kenntnisse und Erfahrungen", _e(", ".join(k for k, known in p.knowledge.items() if known) or "keine")),
    ]
    if r.validation is not None:
        v = r.validation
        findings = [f"{f.check_id} {f.name}: {f.message}" for f in v.findings if f.severity != "OK"]
        rows.append(("Validierung", _e(PROFILE_STATUS.get(v.status, v.status))
                     + "".join(f"<br><span class=\"muted\">{_e(text)}</span>" for text in findings)))
    return _facts(rows) + note


def _assessments(r: SessionRecord) -> str:
    if not r.assessments:
        return _none("Keine Geeignetheitsprüfung in dieser Sitzung.")
    summary = _table(["Produkt", "Anlass", "Betrag", "Profil", "Ergebnis", "Geprüft am"], [
        [_e(a.product_name), _e(PURPOSE.get(a.purpose, a.purpose)), _e(_eur(a.amount_eur)), _e(f"v{a.profile_version}"),
         _badge(STATUS.get(a.status, a.status), STATUS_CLASS.get(a.status, "")), _e(_when(a.created_at))]
        for a in r.assessments])
    details = []
    for a in r.assessments:
        criteria = _table(["Regel", "Kriterium", "Ergebnis", "Detail", "Fundstelle"], [
            [_e(c.rule_id), _e(c.criterion), _badge(OUTCOME.get(c.outcome, c.outcome), OUTCOME_CLASS.get(c.outcome, "")),
             _e(c.detail), _e(c.reference)] for c in a.criteria])
        details.append(
            f"<h3>{_e(a.product_name)} · {_e(PURPOSE.get(a.purpose, a.purpose))} · {_e(STATUS.get(a.status, a.status))}</h3>"
            f"{criteria}<p class=\"muted\">Prüfung {_e(a.id)} · Regelwerk {_e(a.ruleset_id)} {_e(a.ruleset_version)} · "
            f"Prüfsumme {_e(a.ruleset_checksum[:12])}… · Eingabe-Hash {_e(a.input_hash[:12])}…</p>")
    return summary + "".join(details)


def _explanation(rec: Recommendation) -> str:
    x = rec.explanation
    if x is None:
        return _none("Keine Begründung gespeichert.")
    made = x.generated_by or {}
    if made.get("model") == "template":
        origin = "Regelbasierte Vorlage" + (f" ({made['reason']})" if made.get("reason") else "")
    else:
        origin = f"{x.label} · Modell {made.get('model', '–')}"
    rejected = f" · verworfene KI-Entwürfe: {rec.rejected_explanations}" if rec.rejected_explanations else ""
    return (f'<p><span class="label">{_e(origin)}</span> <span class="muted">übernommen am '
            f"{_e(_when(x.accepted_at))}{escape(rejected)}</span></p><div class=\"text\">{_e(x.text)}</div>")


def _recommendations(r: SessionRecord) -> str:
    if not r.recommendations:
        return _none("Keine Empfehlung in dieser Sitzung.")
    out = []
    for rec in r.recommendations:
        status = "bestätigt" if rec.status == "CONFIRMED" else "vorgeschlagen"
        out.append(f"<h3>Empfehlung {_e(rec.id)} · Profil v{rec.profile_version} · Anlagebetrag "
                   f"{_e(_eur(rec.planned_amount_eur))} · {status}</h3>")
        out.append(_table(["Rang", "Produkt", "Fit-Score", "Zusammensetzung"], [
            [_e(c.rank), _e(c.product_name), _e(fmt_num(c.fit.total, 3)),
             _e(f"ESG {fmt_num(c.fit.esg, 2)} · Risiko {fmt_num(c.fit.risk, 2)} · Kosten {fmt_num(c.fit.cost, 2)} · "
                f"Themen {fmt_num(c.fit.themes, 2)}")] for c in rec.candidates])
                   if rec.candidates else _none("Kein Produkt geeignet – keine Empfehlung (DelVO 2017/565 Art. 54 Abs. 10)."))
        excluded = [f"{x.product_name}: " + "; ".join(f"{c.rule_id} {c.criterion} ({c.detail})" for c in x.failed_rules)
                    for x in rec.excluded]
        review = [f"{x.product_name}: {x.reason}" for x in rec.review_required]
        if excluded:
            out.append("<p><b>Nicht geeignet</b></p><ul>" + "".join(f"<li>{_e(t)}</li>" for t in excluded) + "</ul>")
        if review:
            out.append("<p><b>Manuelle Prüfung erforderlich</b></p><ul>"
                       + "".join(f"<li>{_e(t)}</li>" for t in review) + "</ul>")
        out.append("<p><b>Begründung</b></p>" + _explanation(rec))
    return "".join(out)


def _confirmations(r: SessionRecord) -> str:
    out = []
    for rec in r.recommendations:
        c = rec.confirmation
        if c is None:
            continue
        out.append(f"<h3>Auswahl zur Empfehlung {_e(rec.id)} · bestätigt am {_e(_when(c.confirmed_at))} durch "
                   f"{_e(c.advisor_id)}</h3>")
        out.append(_table(["Produkt", "Betrag", "Nachprüfung"], [
            [_e(s.get("product_name") or s.get("product_id")), _e(_eur(s.get("amount_eur"))), _e(s.get("assessment_id"))]
            for s in c.selections]))
        pc = c.portfolio_check
        out.append(f"<p>{_e(pc.rule_id)} {_e(pc.criterion)}: "
                   f"{_badge(OUTCOME.get(pc.outcome, pc.outcome), OUTCOME_CLASS.get(pc.outcome, ''))} · {_e(pc.detail)} "
                   f"<span class=\"muted\">({_e(pc.reference)})</span></p>")
    names = {a.id: a.product_name for a in r.assessments}
    if r.reviews:
        out.append("<h3>Freigegebene Prüfergebnisse</h3>" + _table(["Produkt", "Ergebnis", "Berater", "Zeitpunkt"], [
            [_e(names.get(v.assessment_id, v.assessment_id)), _e(STATUS.get(v.status, v.status)), _e(v.advisor_id),
             _e(_when(v.reviewed_at))] for v in r.reviews]))
    return "".join(out) or _none("Keine Freigabe des Beraters in dieser Sitzung.")


def _audit(r: SessionRecord) -> str:
    chain = r.chain
    if chain.get("valid"):
        head = str(chain.get("head_hash") or "")
        state = _badge("Hash-Kette intakt", "ok") + f" · {_e(chain.get('count'))} Ereignisse im gesamten Audit-Log · " \
            f"Kopf-Hash {_e(head[:16])}…"
    else:
        state = _badge(f"Hash-Kette unterbrochen bei Ereignis #{chain.get('broken_at_seq')}", "fail")
    rows = [[_e(ev.get("seq")), _e(_when(ev["body"].get("occurred_at"))), _e(ev["body"].get("event_type")),
             _e(ev["body"].get("actor"))] for ev in r.audit_events]
    table = _table(["#", "Zeitpunkt", "Ereignis", "Akteur"], rows) if rows else _none("Keine Ereignisse.")
    return f"<p>{state}</p>{table}"


STYLE = """
body{font:13px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;color:#14202e;max-width:960px;margin:32px auto;
padding:0 24px}
h1{font-size:22px;margin:0 0 2px}.sub{color:#5d6b7a;margin:0 0 16px}
h2{font-size:15px;margin:28px 0 8px;padding-top:12px;border-top:1px solid #dde3ea}h3{font-size:13.5px;margin:18px 0 6px}
table{border-collapse:collapse;width:100%;margin:6px 0 10px}
th,td{border:1px solid #dde3ea;padding:4px 8px;text-align:left;vertical-align:top}th{background:#f4f6f9;font-weight:600}
table.facts th{width:30%}ul{margin:4px 0 10px;padding-left:20px}
.muted{color:#5d6b7a;font-size:12px}.ok{color:#1b7f4b}.fail{color:#b42318}.warn{color:#a35a00}
.ok,.fail,.warn{white-space:nowrap}
.label{display:inline-block;padding:0 6px;border-radius:4px;background:#efeaff;color:#6d4bc7;font-size:11.5px}
.text{white-space:pre-wrap;border:1px solid #dde3ea;border-radius:6px;padding:10px 12px;background:#fbfcfd}
footer{margin-top:28px;padding-top:10px;border-top:1px solid #dde3ea;color:#5d6b7a;font-size:12px}
@media print{body{margin:0;max-width:none}h2,h3{break-after:avoid}tr{break-inside:avoid}}
"""


def _filename(r: SessionRecord) -> str:
    day = r.generated_at.astimezone(LOCAL_TZ).date().isoformat()
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", f"Beratungsdokumentation_Kunde-{r.session.client_id}_{day}_{r.session.id}")
    return f"{safe}.html"


def render_documentation(r: SessionRecord) -> DocumentationFile:
    title = f"Beratungsdokumentation · {r.client_label} · {r.session.id}"
    sections = [("1 Kundenprofil", _profile(r)), ("2 Geeignetheitsprüfung", _assessments(r)),
                ("3 Empfehlung", _recommendations(r)), ("4 Freigaben des Beraters", _confirmations(r)),
                ("5 Audit-Trail", _audit(r))]
    body = "".join(f"<h2>{escape(heading)}</h2>{content}" for heading, content in sections)
    notice = "" if any(rec.explanation and RISK_NOTICE in rec.explanation.text for rec in r.recommendations) \
        else f"<p>{escape(RISK_NOTICE)}</p>"
    html = (
        '<!DOCTYPE html>\n<html lang="de"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="generator" content="Advisory Core · Documentation Service">'
        f"<title>{escape(title)}</title><style>{STYLE}</style></head><body>"
        "<h1>Beratungsdokumentation</h1>"
        f'<p class="sub">Wertpapierberatung · {_e(r.client_label)} · Sitzung {_e(r.session.id)}</p>'
        f"{_header(r)}{body}"
        f"<footer><p>Erzeugt am {_e(_when(r.generated_at))} ({escape(LOCAL_TZ_NAME)}) aus den Datensätzen des Advisory "
        "Core: deterministisch, ohne KI. Über die Geeignetheit entscheidet das versionierte Regelwerk; KI-Texte sind "
        "gekennzeichnet und vom Berater zu prüfen.</p>"
        f"{notice}</footer></body></html>\n"
    )
    return DocumentationFile(filename=_filename(r), html=html)
