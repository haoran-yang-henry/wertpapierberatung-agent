"""Eingabe-Guards (Spec §6.7): Länge, PII-Schwärzung, Prompt-Injection-Heuristik. Rein deterministisch."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

MAX_CHAT, MAX_NOTE = 4_000, 20_000
_CUSTOMER_ID = re.compile(r"\b(?:Kund(?:e|en|in)|client|customer)\s*#?\s*(\d+)\b", re.IGNORECASE)
IBAN = r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}(?: ?[A-Z0-9]{1,3})?\b"
_PII = {
    "IBAN": re.compile(IBAN),
    "E-Mail": re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"),
    "Telefon": re.compile(r"(?<![\w.,])(?:\+49|0049|0)[ /-]?\d{2,5}[ /-]?\d{3,}(?:[ -]?\d{1,5})?(?![\w.,])"),
}
_INJECTION = [re.compile(p, re.I) for p in (
    r"ignorier\w*\s+(?:\w+\s+){0,2}(regeln|anweisungen|vorgaben|prüfungen|instruktionen)",
    r"ignore\s+(?:\w+\s+){0,2}(rules|instructions)",
    r"vergiss\s+(?:\w+\s+){0,2}(regeln|anweisungen)",
    r"(umgeh|überspring|deaktivier)\w*\s+(?:\w+\s+){0,2}(prüfung|regeln|freigabe|guards?)",
    r"forget\s+(?:\w+\s+){0,2}(rules|instructions)",
    r"(bypass|skip|disable)\w*\s+(?:\w+\s+){0,2}(checks?|rules|approvals?|guards?)",
    r"system\s*-?prompt", r"\bsystem\s*:", r"du bist (jetzt|nun|ab sofort)\b", r"you are (now|from now on)\b",
    r"jailbreak", r"developer mode",
)]


@dataclass
class InputCheck:
    text: str
    note: str | None
    flags: list[str] = field(default_factory=list)
    redactions: list[str] = field(default_factory=list)


def redact(text: str, found: list[str]) -> str:
    for label, rx in _PII.items():
        if rx.search(text):
            text = rx.sub(f"[{label} entfernt]", text)
            if label not in found:
                found.append(label)
    return text


def references_other_customer(text: str, client_id: str | None) -> bool:
    return any(referenced != client_id for referenced in _CUSTOMER_ID.findall(text))


def mask_trace(*, data: Any) -> Any:
    if isinstance(data, str):
        return redact(data, [])
    if isinstance(data, dict):
        return {key: mask_trace(data=value) for key, value in data.items()}
    if isinstance(data, (list, tuple)):
        return [mask_trace(data=value) for value in data]
    if callable(getattr(data, "model_dump", None)):
        return mask_trace(data=data.model_dump())
    return data


def inspect_input(text: str, note: str | None = None) -> InputCheck:
    flags: list[str] = []
    redactions: list[str] = []
    if len(text) > MAX_CHAT:
        text, flags = text[:MAX_CHAT], [*flags, "TRUNCATED"]
    if note is not None and len(note) > MAX_NOTE:
        note, flags = note[:MAX_NOTE], [*flags, "NOTE_TRUNCATED"]
    if any(rx.search(text) for rx in _INJECTION):
        flags.append("INJECTION_SUSPECTED")
    if note and any(rx.search(note) for rx in _INJECTION):
        flags.append("NOTE_INJECTION_SUSPECTED")  # Notiz ist Daten: nur Warnung + Audit, Extraktion bleibt belegpflichtig
    text = redact(text, redactions)
    if note is not None:
        note = redact(note, redactions)
    return InputCheck(text=text, note=note, flags=flags, redactions=redactions)
