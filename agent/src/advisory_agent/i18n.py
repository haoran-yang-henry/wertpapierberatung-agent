"""Sprache je Anfrage (Deutsch oder Englisch) für Oberfläche und Agent-Antworten.

Die Berater-UI sendet ``Accept-Language`` (``de`` oder ``en``). Ein Lauf trägt die Sprache als ``lang`` im Graph-State:
Fortsetzungen nach einer Bestätigung und der gespeicherte Verlauf bleiben so in der Sprache ihres Turns. Fachdokumente
aus dem Core (Begründung, Regeltexte, Fundstellen, Validierungsbefunde) bleiben deutsch.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal

Lang = Literal["de", "en"]


def negotiate(accept_language: str | None) -> Lang:
    """Erste unterstützte Sprache aus ``Accept-Language``; ohne passende Angabe Deutsch."""
    for part in (accept_language or "").split(","):
        tag = part.split(";", 1)[0].strip().lower()
        if tag.startswith("en"):
            return "en"
        if tag.startswith("de"):
            return "de"
    return "de"


def lang_of(state: Mapping[str, Any] | None) -> Lang:
    return "en" if (state or {}).get("lang") == "en" else "de"


def tr(lang: str | None, de: str, en: str) -> str:
    """Text in der Sprache des Turns. Deutsch ist Quelle und Rückfall."""
    return en if lang == "en" else de


def decimal(value: float, digits: int, lang: str | None) -> str:
    """Zahl mit fester Nachkommastelle: 0,40 (de) bzw. 0.40 (en)."""
    text = f"{value:.{digits}f}"
    return text if lang == "en" else text.replace(".", ",")


def eur(value: float | int | str | None, lang: str | None = "de") -> str:
    """Betrag ohne Nachkommastellen: 50.000 € (de) bzw. €50,000 (en)."""
    if value is None:
        return "–"
    grouped = f"{float(value):,.0f}"
    return f"€{grouped}" if lang == "en" else f"{grouped.replace(',', '.')} €"
