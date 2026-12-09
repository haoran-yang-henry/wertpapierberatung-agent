"""LLM-Gateway: Modellregister je Aufgabe, versionierte Prompts, Structured Output und Offline-Fallbacks.

Das LLM wird nur an vier Stellen genutzt (Routing, Extraktion, Begründung, Q&A). Jede Stelle hat einen
deterministischen Fallback – die Demo läuft auch ohne API-Schlüssel, und ein LLM-Ausfall blockiert nie das Geschäft.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cache
from pathlib import Path
from typing import Any, Literal, TypeVar

from anthropic import transform_schema
from langchain_anthropic import ChatAnthropic
from langchain_core.messages import BaseMessage
from langchain_core.runnables import Runnable
from pydantic import BaseModel, ConfigDict

from advisory_agent.config import AgentSettings
from advisory_agent.i18n import tr

PROMPTS = Path(__file__).parent / "prompts"


@dataclass(frozen=True)
class TaskSpec:
    model: str
    effort: str
    max_tokens: int  # inkl. adaptivem Thinking
    prompt: str
    name: str  # Name der Generation im Trace: Verb zuerst, stabil, ohne Modellnamen (Filter/Evaluatoren hängen daran)


TASKS: dict[str, TaskSpec] = {
    "router": TaskSpec("claude-haiku-5-5", "low", 2000, "router@4", "classify-intent"),
    "extraction": TaskSpec("claude-sonnet-5-5", "medium", 8000, "extraction@1", "extract-profile-fields"),
    "explanation": TaskSpec("claude-sonnet-5-5", "low", 3000, "explanation@1", "write-explanation"),
    "assessment_explanation": TaskSpec("claude-sonnet-5-5", "low", 700, "assessment-explanation@1", "explain-suitability-assessment"),
    "qa": TaskSpec("claude-sonnet-5-5", "medium", 6000, "qa@3", "answer-question"),
}
# Adaptives Thinking mit Zusammenfassung: Ohne "display" liefern die Modelle leere Thinking-Blöcke – dann fehlt im
# Trace, warum das Modell so entschieden hat. Abgerechnet wird das volle Thinking unabhängig von der Anzeige.
THINKING = {"type": "adaptive", "display": "summarized"}
M = TypeVar("M", bound=BaseModel)


@cache
def prompt(name: str) -> str:
    return (PROMPTS / f"{name}.md").read_text(encoding="utf-8").strip()


def task_prompt(task: str) -> str:
    """System-Prompt einer Aufgabe. Die Version steht nur in ``TASKS`` – Trace und Aufruf können nicht auseinanderlaufen."""
    return prompt(TASKS[task].prompt)


# =========================================================================== Schemas (Structured Output)
# Hinweis: Structured Outputs unterstützen keine Wertebereichs-Constraints → Prüfung erfolgt im Code.


class SelectionItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    product_ref: str
    amount_eur: float | None


class RouterDecision(BaseModel):
    model_config = ConfigDict(extra="forbid")
    intent: Literal["RECOMMEND", "SELECT", "ASSESS", "QUESTION", "EXTRACT_PROFILE", "OUT_OF_SCOPE"]
    confidence: float
    themes: list[str]
    product_refs: list[str]
    selections: list[SelectionItem]
    reason: str


class ExtractedField(BaseModel):
    model_config = ConfigDict(extra="forbid")
    field: Literal["planned_amount_eur", "objectives", "horizon_years", "loss_capacity_eur",
                   "sustainability_min_share_pct", "knowledge", "risk_attitude"]
    value: str
    evidence_quote: str
    paragraph: int
    confidence: float


class ExtractionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fields: list[ExtractedField]
    not_mentioned: list[str]


# =========================================================================== Gateway


class LLMGateway:
    def __init__(self, settings: AgentSettings) -> None:
        self.settings = settings

    @property
    def online(self) -> bool:
        return self.settings.llm_online

    def chat(self, task: str) -> ChatAnthropic:
        spec = TASKS[task]
        key = self.settings.anthropic_api_key
        return ChatAnthropic(model=spec.model, max_tokens=spec.max_tokens, timeout=60, max_retries=2,
                             reasoning_effort=spec.effort,  # → output_config.effort; keine Sampling-Parameter
                             thinking=THINKING, name=spec.name, metadata={"task": task, "prompt": spec.prompt},
                             api_key=key.get_secret_value() if key else None)  # type: ignore[arg-type]

    def structured(self, task: str, schema: type[BaseModel]) -> Runnable[Any, BaseMessage]:
        """Structured Output als genau ein Modellaufruf (``output_config.format``); Auswertung mit ``parse_structured``.

        Bewusst ohne ``with_structured_output(include_raw=True)``: dessen Parser-Kette erzeugt je Aufruf neun
        Framework-Spans im Trace; so bleibt es bei einer Generation mit dem JSON als Ausgabe."""
        fmt = {"type": "json_schema", "schema": transform_schema(schema)}
        return self.chat(task).bind(output_config={"format": fmt})

    @staticmethod
    def meta(task: str, *, fallback: str | None = None) -> dict[str, Any]:
        spec = TASKS[task]
        if fallback:
            return {"model": "fallback", "fallback": fallback, "prompt_version": spec.prompt}
        return {"model": spec.model, "effort": spec.effort, "prompt_version": spec.prompt}


def parse_structured(message: BaseMessage, schema: type[M]) -> M:
    """Antwort eines ``structured``-Aufrufs validieren (Thinking-Blöcke zählen nicht zu ``.text``)."""
    return schema.model_validate_json(message.text)


# =========================================================================== Offline-Fallbacks (deterministisch)
# Regeln für Deutsch und Englisch: Die Oberfläche sendet Vorschläge in der gewählten Sprache.

_AMOUNT = r"(\d{1,3}(?:\.\d{3})+|\d+(?:,\d+)?)\s*(tsd\.?|k)?\s*(?:€|eur(?:o)?)?"
_AMOUNT_EN = r"(?:€|eur(?:o)?\s)\s*(\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)\s*(k)?"  # €25,000 · EUR 25000 · €25k
_THEMES = {"klima": "Klima", "climate": "Klima", "technologie": "Technologie", "technology": "Technologie",
           "gesundheit": "Gesundheit", "health": "Gesundheit", "wasser": "Wasser", "water": "Wasser"}


def is_greeting(text: str) -> bool:
    return bool(re.fullmatch(r"(?:hallo|hi|hey|hello|guten (?:morgen|tag|abend)|good (?:morning|afternoon|evening)|servus)"
                             r"[!.?\s]*", text.strip(), re.IGNORECASE))


def is_assessment_request(text: str) -> bool:
    return bool(re.match(r"(?:bitte\s+)?(?:prüf(?:e|en\s+sie)?\b|geeignetheit(?:sprüfung)?\s+für\b)"
                         r"|(?:please\s+)?(?:check|assess)\b|suitability\s+(?:check\s+)?(?:of|for)\b",
                         text.strip(), re.IGNORECASE))


_RECOMMEND_REQUEST = re.compile(
    r"(?:bitte\s+)?(?:eine\s+)?empfehlung"
    r"|(?:welche|was\s+für)\s+(?:anlage)?produkte\s+(?:passen|sind\s+geeignet|kommen\s+in\s+frage)"
    r"(?:\s+(?:zum|für\s+den)\s+kunden)?"
    r"|(?:please\s+)?(?:a\s+)?recommendation(?:\s+please)?"
    r"|(?:which|what)\s+(?:investment\s+)?products\s+(?:fit|are\s+suitable|suit)(?:\s+(?:for\s+)?the\s+client)?",
    re.IGNORECASE)


def is_recommendation_request(text: str) -> bool:
    """Feste Formulierungen (u. a. der Vorschlag „Welche Produkte passen?“) sind immer RECOMMEND – ohne LLM.
    Eine vorhandene, aktuelle Empfehlung wird dabei wiederverwendet; nach einer Profiländerung entsteht eine neue."""
    return bool(_RECOMMEND_REQUEST.fullmatch(re.sub(r"\s+", " ", text).strip(" .!?")))


def _selections(t: str) -> list[SelectionItem]:
    """Beträge mit Produkt: „30.000 € in Fonds A“ bzw. „€30,000 in Fonds A“ (englische Schreibweise zuerst, sonst
    läse das deutsche Muster „30,000“ als 30 mit Nachkommastellen)."""
    tail = r"\s+(?:in|into|für|for|auf)\s+(?:den |die |das |the )?([^,;]+?)(?=,|;|\bund\b|\band\b|$)"
    english = re.findall(_AMOUNT_EN + tail, t)
    found = english or re.findall(_AMOUNT + tail, t)
    items = []
    for amount, suffix, ref in found:
        number = amount.replace(",", "") if english else amount.replace(".", "").replace(",", ".")
        items.append(SelectionItem(product_ref=ref.strip(" .!?"), amount_eur=float(number) * (1000 if suffix else 1)))
    return items


def keyword_route(text: str, lang: str | None = "de") -> RouterDecision:
    t = text.lower()
    if is_assessment_request(text):
        return RouterDecision(intent="ASSESS", confidence=0.9, themes=[], product_refs=[text], selections=[],
                              reason=tr(lang, "Einzelprodukt prüfen", "Check a single product"))
    if sel := _selections(t):
        return RouterDecision(intent="SELECT", confidence=0.8, themes=[], product_refs=[], selections=sel,
                              reason=tr(lang, "Auswahl mit Beträgen erkannt (Schlüsselwort-Routing)",
                                        "Selection with amounts recognised (keyword routing)"))
    themes = list(dict.fromkeys(theme for word, theme in _THEMES.items() if word in t))
    if re.search(r"\b(warum|wieso|weshalb|was sagt|was bedeutet|was heißt|erkläre|erklär|welche regel|begründ|vergleich|unterschied"
                 r"|why|what does|what is|what's|explain|which rule|compare|difference)"
                 r"|art\.\s*\d|§", t):
        # „Vergleiche A und B“: jede Nennung einzeln auflösen; Teile ohne Produkt bleiben bei Rückfragen folgenlos
        refs = [part.strip() for part in re.split(r",|;|\s+und\s+|\s+and\s+", text) if part.strip()]
        return RouterDecision(intent="QUESTION", confidence=0.75, themes=[], product_refs=refs, selections=[],
                              reason=tr(lang, "Rückfrage erkannt (Schlüsselwort-Routing)",
                                        "Question recognised (keyword routing)"))
    if re.search(r"passen|geeignet|empfehl|vorschlag|welche (anlage)?produkte|anlageprodukte|was kommt in frage"
                 r"|\bfit\b|suitable|recommend|suggest|which (?:investment )?products|investment products", t):
        return RouterDecision(intent="RECOMMEND", confidence=0.8, themes=themes, product_refs=[], selections=[],
                              reason=tr(lang, "Bitte um Empfehlung erkannt (Schlüsselwort-Routing)",
                                        "Request for a recommendation recognised (keyword routing)"))
    if re.search(r"notiz|gesprächsnotiz|auswerten|\bnote\b|analy[sz]e the", t):
        return RouterDecision(intent="EXTRACT_PROFILE", confidence=0.7, themes=[], product_refs=[], selections=[],
                              reason=tr(lang, "Notizauswertung erkannt (Schlüsselwort-Routing)",
                                        "Note analysis recognised (keyword routing)"))
    return RouterDecision(intent="OUT_OF_SCOPE", confidence=0.4, themes=[], product_refs=[], selections=[],
                          reason=tr(lang, "Kein unterstütztes Anliegen erkannt (Schlüsselwort-Routing)",
                                    "No supported request recognised (keyword routing)"))


def _sentence_with(note: str, pattern: str) -> tuple[str, int] | None:
    for i, para in enumerate([p for p in re.split(r"\n\s*\n", note.strip()) if p.strip()], start=1):
        for sentence in re.split(r"(?<=[.;!?])\s+", para):
            if re.search(pattern, sentence, re.I):
                return re.sub(r"^\(\d+\)\s*", "", sentence).strip(), i
    return None


def regex_extract(note: str) -> ExtractionResult:
    """Fallback ohne LLM: einfache Muster. Dient der Demo ohne Netz – das LLM ist hier deutlich robuster."""
    fields: list[ExtractedField] = []

    def add(field: str, value: str, hit: tuple[str, int] | None, conf: float = 0.6) -> None:
        if hit:
            fields.append(ExtractedField(field=field, value=value, evidence_quote=hit[0], paragraph=hit[1],  # type: ignore[arg-type]
                                         confidence=conf))

    if hit := _sentence_with(note, r"\d[\d.]*\s*€"):
        amount = re.search(r"(\d{1,3}(?:\.\d{3})+|\d+)\s*€", hit[0])
        if amount:
            add("planned_amount_eur", amount.group(1).replace(".", ""), hit)
    if hit := _sentence_with(note, r"Vermögensaufbau|Altersvorsorge|Kapitalerhalt"):
        goal = re.search(r"Vermögensaufbau|Altersvorsorge|Kapitalerhalt", hit[0])
        add("objectives", goal.group(0) if goal else "", hit)
    if hit := _sentence_with(note, r"\d+\s*%[^.]*nachhaltig"):
        pct = re.search(r"(\d+)\s*%", hit[0])
        add("sustainability_min_share_pct", pct.group(1) if pct else "", hit)
    if hit := _sentence_with(note, r"\d+\s*[–-]\s*\d+\s*Jahr|\d+\s*Jahr"):
        years = re.search(r"\d+\s*[–-]\s*\d+|\d+", hit[0])
        add("horizon_years", years.group(0).replace("–", "-").replace(" ", "") if years else "", hit)
    if hit := _sentence_with(note, r"Erfahrung"):
        parts = [f"{k}: {'nein' if re.search(rf'keine?\s+(mit\s+)?{k}', hit[0], re.I) else 'ja'}"
                 for k in ("Fonds", "ETF", "Aktien", "Anleihen", "Derivate") if re.search(k, hit[0], re.I)]
        add("knowledge", ", ".join(parts), hit)
    if hit := _sentence_with(note, r"aussitzen|halten|nachkaufen|verkaufen"):
        attitude = "halten" if re.search(r"aussitzen|halten", hit[0], re.I) else (
            "nachkaufen" if "nachkauf" in hit[0].lower() else "teilweise verkaufen")
        add("risk_attitude", attitude, hit)
    mentioned = {f.field for f in fields}
    not_mentioned = [f for f in ("planned_amount_eur", "objectives", "horizon_years", "loss_capacity_eur",
                                 "sustainability_min_share_pct", "knowledge", "risk_attitude") if f not in mentioned]
    return ExtractionResult(fields=fields, not_mentioned=not_mentioned)


def parse_paragraphs(text: str, candidates: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Zerlegt die LLM-Ausgabe ("### Produktname" + Absatz) in Absätze je Kandidat."""
    by_name = {c["product"].lower(): c["product_id"] for c in candidates}
    out: list[dict[str, str]] = []
    for block in re.split(r"^#{2,4}\s*", text, flags=re.M):
        if not block.strip():
            continue
        heading, _, body = block.partition("\n")
        pid = by_name.get(re.sub(r"[*_`]", "", heading).strip().lower())
        if pid and body.strip():
            out.append({"product_id": pid, "text": re.sub(r"\s+", " ", body).strip()})
    return out
