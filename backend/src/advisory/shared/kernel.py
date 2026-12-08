"""Shared Kernel: Typen, Fehler, Domain Events und Hilfsfunktionen, die alle Bounded Contexts teilen.

Bewusst klein gehalten – alles, was hier steht, ist für jeden Kontext gleich gemeint.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Any, Literal

from pydantic import PlainSerializer

# --------------------------------------------------------------------------- Typen

RiskClass = Literal["A", "B", "C", "D", "E"]
RISK_CLASSES: tuple[str, ...] = ("A", "B", "C", "D", "E")

# Gemeinsames Vokabular von Kundenprofil (F01) und Zielmarkt (Katalog/EMT): R-04 und R-05 vergleichen die
# Werte wörtlich. Freitext im Profil („Wachstum“) würde jede Zielmarktprüfung scheitern lassen.
KNOWLEDGE_LEVELS: tuple[str, ...] = ("Basis", "Erweitert", "Experte")
INVESTMENT_OBJECTIVES: tuple[str, ...] = ("Vermögensaufbau", "Altersvorsorge", "Ertrag", "Kapitalerhalt")
KNOWLEDGE_CATEGORIES: tuple[str, ...] = ("Fonds", "ETF", "Anleihen", "Aktien", "Derivate", "Zertifikate")


def risk_index(rc: str) -> int:
    """A = 1 … E = 5 (wie in Spec §5.4)."""
    return RISK_CLASSES.index(rc) + 1


def _money_json(v: Decimal) -> int | float:
    return int(v) if v == v.to_integral_value() else float(v)


# Beträge intern als Decimal, in JSON als Zahl (keine Strings), max. 2 Nachkommastellen fachlich.
Money = Annotated[Decimal, PlainSerializer(_money_json, return_type=int | float, when_used="json")]
Pct = Money  # Prozentwerte gleich behandelt
Score = Annotated[Decimal, PlainSerializer(float, return_type=float, when_used="json")]  # z. B. Fit-Score 0.805


def D(x: Any) -> Decimal:
    if isinstance(x, Decimal):
        return x
    if isinstance(x, float):
        return Decimal(repr(x))
    return Decimal(str(x))


def q3(x: Decimal) -> Decimal:
    return x.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


def utcnow() -> datetime:
    return datetime.now(UTC)


# --------------------------------------------------------------------------- Formatierung (de-DE)


def fmt_num(v: Decimal | int | float, decimals: int | None = None) -> str:
    """Deutsche Zahlendarstellung: 17500 → '17.500', 1.2 → '1,20' (mit decimals=2)."""
    d = D(v)
    if decimals is None:
        decimals = 0 if d == d.to_integral_value() else max(0, -d.normalize().as_tuple().exponent)  # type: ignore[operator]
    s = f"{d:,.{decimals}f}"
    return s.replace(",", "§").replace(".", ",").replace("§", ".")


def fmt_eur(v: Decimal | int | float) -> str:
    return f"{fmt_num(v)} €"


def fmt_pct(v: Decimal | int | float) -> str:
    return f"{fmt_num(v)} %"


# --------------------------------------------------------------------------- JSON / Hashing


def _json_default(o: Any) -> Any:
    if isinstance(o, Decimal):
        return _money_json(o)
    if isinstance(o, datetime):
        return o.isoformat()
    if isinstance(o, date):
        return o.isoformat()
    if hasattr(o, "model_dump"):
        return o.model_dump(mode="json")
    raise TypeError(f"not JSON serializable: {type(o)!r}")


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=_json_default)


def to_jsonable(obj: Any) -> Any:
    """Normalisiert ein Objekt auf reine JSON-Typen (stabil für Hashing und JSONB-Roundtrip)."""
    return json.loads(canonical_json(obj))


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------- Text-Normalisierung

_QUOTES = str.maketrans({"„": '"', "“": '"', "”": '"', "‚": "'", "‘": "'", "’": "'", "«": '"', "»": '"', "–": "-", "—": "-", " ": " "})


def normalize_text(s: str) -> str:
    """Für Zitatvergleiche: Anführungszeichen/Gedankenstriche vereinheitlichen, Whitespace zusammenfassen."""
    return re.sub(r"\s+", " ", s.translate(_QUOTES)).strip().lower()


# --------------------------------------------------------------------------- Fehler (→ RFC 9457)


class DomainError(Exception):
    status: int = 400
    code: str = "domain-error"
    title: str = "Fachlicher Fehler"

    def __init__(self, detail: str, **extensions: Any) -> None:
        super().__init__(detail)
        self.detail = detail
        self.extensions = extensions


class NotFound(DomainError):
    status, code, title = 404, "not-found", "Nicht gefunden"


class InvariantViolation(DomainError):
    """Ein fachlicher Vorbedingungs- oder Zustandsfehler (z. B. veraltete Profilversion)."""

    status, code, title = 409, "invariant-violation", "Fachliche Vorbedingung verletzt"


class Forbidden(DomainError):
    """Der Aufrufer darf diese Entscheidung nicht treffen (z. B. Berater gehört nicht zur Sitzung)."""

    status, code, title = 403, "forbidden", "Nicht berechtigt"


class PolicyViolation(DomainError):
    """Ein Inhalt verletzt eine Richtlinie (z. B. Ausgabe-Guards G-01…G-05)."""

    status, code, title = 422, "policy-violation", "Richtlinie verletzt"


# --------------------------------------------------------------------------- Domain Events


@dataclass(frozen=True)
class DomainEvent:
    type: str
    payload: dict[str, Any]
    session_id: str | None = None
    actor: str = "system"
    occurred_at: datetime = field(default_factory=utcnow)


EventHandler = Callable[[DomainEvent], Awaitable[None]]


class EventBus:
    """In-Process Event Bus. Für den Prototyp synchron-await; Ziel: Outbox + Broker."""

    def __init__(self) -> None:
        self._handlers: list[EventHandler] = []

    def subscribe(self, handler: EventHandler) -> None:
        self._handlers.append(handler)

    async def publish(self, event: DomainEvent) -> None:
        for h in self._handlers:
            await h(event)


@dataclass
class Clock:
    """Stichtag für fachliche Prüfungen (z. B. V-02 Aktualität). Fest einstellbar für Demo und Tests."""

    as_of_override: date | None = None

    def today(self) -> date:
        return self.as_of_override or utcnow().date()
