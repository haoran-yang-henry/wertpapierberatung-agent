"""Catalog (Supporting Subdomain): Produktstammdaten und Zielmarkt – read-only Referenzdaten."""

from __future__ import annotations

import re

from pydantic import BaseModel, ConfigDict, computed_field

from advisory.shared.kernel import NotFound, Pct, RiskClass, normalize_text


class TargetMarket(BaseModel):
    """Zielmarkt nach MiFID II Art. 16 Abs. 3 / Art. 24 Abs. 2 – fachliches Modell, unabhängig vom EMT-Format."""

    model_config = ConfigDict(frozen=True)

    client_types: list[str]
    knowledge_min: str
    objectives: list[str]
    negative_objectives: list[str] = []
    source: str


class Product(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    isin: str
    name: str
    aliases: list[str] = []
    product_type: str
    knowledge_category: str
    sri: int | None
    risk_class: RiskClass | None
    holding_years: int | None
    sustainable_share_pct: Pct | None = None
    sfdr_article: int | None = None
    ongoing_costs_pct: Pct | None
    themes: list[str] = []
    marketable: bool = True
    target_market: TargetMarket | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def master_data_complete(self) -> bool:
        """Für R-06: Pflichtstammdaten (SRI, Klasse, Haltedauer, Kosten, Kategorie) vorhanden."""
        return all(v is not None for v in (self.sri, self.risk_class, self.holding_years,
                                           self.ongoing_costs_pct, self.knowledge_category))

    @property
    def short_code(self) -> str:
        """Kurzbezeichnung im Demo-Pool (\"A\" für \"Nachhaltigkeitsfonds A\")."""
        last = self.name.split()[-1]
        return last if len(last) == 1 else ""

    def names(self) -> list[str]:
        return [self.name, *self.aliases]


class ResolveResult(BaseModel):
    ref: str
    status: str  # MATCH | AMBIGUOUS | NONE
    product_id: str | None = None
    product_name: str | None = None
    candidates: list[str] = []


class ProductCatalog:
    """Produktpool. Auflösung von Produktnennungen ist deterministisch – das LLM rät nie Produkte."""

    def __init__(self, products: list[Product]) -> None:
        self._by_id = {p.id: p for p in products}

    def list(self, *, marketable_only: bool = True) -> list[Product]:
        return [p for p in self._by_id.values() if p.marketable or not marketable_only]

    def get(self, product_id: str) -> Product:
        try:
            return self._by_id[product_id]
        except KeyError:
            raise NotFound(f"Produkt {product_id} nicht gefunden", product_id=product_id) from None

    def resolve(self, ref: str) -> ResolveResult:
        n = normalize_text(ref)
        exact = [p for p in self._by_id.values()
                 if n in {normalize_text(x) for x in (p.id, p.isin, p.short_code, *p.names()) if x}]
        if len(exact) == 1:
            return self._match(ref, exact[0])
        # Produktname/Alias kommt als ganzes Wort in der Nennung vor ("Warum nicht der Technologie-ETF C?").
        # Eine Nennung innerhalb einer längeren ("Technologie-ETF" in "Technologie-ETF C") zählt nicht extra.
        # Nennt der Text mehrere Produkte, wird keines still gewählt: AMBIGUOUS, Kandidaten in Textreihenfolge.
        spans: list[tuple[int, int, Product]] = []
        for p in self._by_id.values():
            for name in p.names():
                pattern = rf"(?<![\w-]){re.escape(normalize_text(name))}(?![\w-])"
                spans += [(m.start(), m.end(), p) for m in re.finditer(pattern, n)]
        outer = [(start, end, p) for start, end, p in spans
                 if not any(s <= start and end <= e and (s, e) != (start, end) for s, e, _ in spans)]
        found = list({p.id: p for _, _, p in sorted(outer, key=lambda span: span[0])}.values())
        if len(found) == 1:
            return self._match(ref, found[0])
        if found:
            return ResolveResult(ref=ref, status="AMBIGUOUS", candidates=[p.name for p in found])
        return ResolveResult(ref=ref, status="NONE")

    @staticmethod
    def _match(ref: str, p: Product) -> ResolveResult:
        return ResolveResult(ref=ref, status="MATCH", product_id=p.id, product_name=p.name)
