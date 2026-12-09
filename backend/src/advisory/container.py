"""Composition Root: verdrahtet Ports mit Adaptern. Einziger Ort, der Infrastruktur und Kontexte zusammenführt."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from advisory.audit.service import AuditService
from advisory.catalog.domain import ProductCatalog
from advisory.catalog.service import load_catalog
from advisory.config import Settings
from advisory.documentation.service import DocumentationService
from advisory.infrastructure import stores
from advisory.infrastructure.embeddings import BgeM3Embeddings
from advisory.infrastructure.migrate import upgrade_schema
from advisory.knowledge.service import KnowledgeService
from advisory.profiling.domain import RiskScoringScheme
from advisory.profiling.service import ProfilingService
from advisory.recommendation.domain import FitWeights
from advisory.recommendation.service import RecommendationService
from advisory.sessions.service import SessionService
from advisory.shared.kernel import Clock, EventBus
from advisory.suitability.domain import RuleSet
from advisory.suitability.service import SuitabilityService

DATA = Path(__file__).parent / "data"


@dataclass
class Container:
    settings: Settings
    clock: Clock
    bus: EventBus
    catalog: ProductCatalog
    profiling: ProfilingService
    suitability: SuitabilityService
    recommendations: RecommendationService
    knowledge: KnowledgeService
    sessions: SessionService
    audit: AuditService
    documentation: DocumentationService
    uow: Any = None  # Unit of Work je schreibendem Request (WriteTransactionMiddleware)
    idempotency: Any = None
    pool: Any = None
    memory: tuple[Any, ...] = ()

    async def seed(self) -> None:
        clients = json.loads((DATA / "clients.json").read_text(encoding="utf-8"))
        await self.profiling.seed(clients["profiles"])
        await self.knowledge.seed(DATA)

    def sources(self) -> list[dict[str, Any]]:
        """Führende Daten im Prototyp: synthetische Auszüge an Stelle der Enterprise-APIs (Folie 7). Jede Quelle
        kommt über einen Adapter in ein fachliches Modell, Regeln lesen nie das Rohformat."""
        products = self.catalog.list(marketable_only=False)
        with_tm = sum(1 for p in products if p.target_market is not None)
        retrieval = self.knowledge.status()
        return [
            {"id": "crm", "name": "Kundenstammdaten (CRM)", "mode": "demo",
             "detail": f"{len(self.profiling.client_ids())} Kunden, synthetisch · Profilversionen im Core"},
            {"id": "products", "name": "Produktstammdaten", "mode": "demo", "detail": f"{len(products)} Produkte, synthetisch"},
            {"id": "emt", "name": "Zielmarktdaten (EMT)", "mode": "demo",
             "detail": f"{with_tm} von {len(products)} Produkten · ACL übersetzt EMT-Felder in den Zielmarkt"},
            {"id": "documents", "name": "Regelwerk & Dokumente", "mode": "active",
             "detail": f"{retrieval['chunks']} Fundstellen mit Gültigkeitsdatum"},
        ]

    async def reset(self) -> None:
        if self.pool is not None:
            await stores.truncate_all(self.pool)
        for m in self.memory:
            m.clear()
        await self.seed()

    async def close(self) -> None:
        if self.pool is not None:
            await self.pool.close()


async def build_container(settings: Settings | None = None) -> Container:
    settings = settings or Settings()
    pool = None
    embeddings = None
    if settings.core_storage == "postgres":
        if settings.app_env != "prod":
            await asyncio.to_thread(upgrade_schema, settings.database_url)
        if settings.embeddings_url:
            embeddings = BgeM3Embeddings(settings.embeddings_url)
        pool = await stores.open_pool(settings.database_url)
        store, audit_log, index = stores.PgDocumentStore(pool), stores.PgAuditLog(pool), stores.PgKnowledgeIndex(pool)
        uow, idempotency = stores.PgUnitOfWork(pool), stores.PgIdempotencyStore(pool)
        memory: tuple[Any, ...] = ()
    else:
        store, audit_log, index = stores.MemoryDocumentStore(), stores.MemoryAuditLog(), None
        uow, idempotency = stores.MemoryUnitOfWork(), stores.MemoryIdempotencyStore()
        memory = (store, audit_log, idempotency)

    clock, bus = Clock(settings.as_of_date), EventBus()
    clients = json.loads((DATA / "clients.json").read_text(encoding="utf-8"))["clients"]
    scheme = RiskScoringScheme(**yaml.safe_load((DATA / "scoring" / "risk-scoring-1.0.yaml").read_text(encoding="utf-8")))
    weights = FitWeights(**yaml.safe_load((DATA / "scoring" / "fit-weights-1.0.yaml").read_text(encoding="utf-8")))
    ruleset = RuleSet.from_yaml((DATA / "rulesets" / "suitability-1.0.yaml").read_text(encoding="utf-8"),
                                allow_draft=settings.app_env == "dev")

    catalog = load_catalog(DATA)
    sessions = SessionService(store, bus)
    profiling = ProfilingService(store, bus, clock, scheme, clients, planned_amount_of=sessions.planned_amount)
    suitability = SuitabilityService(store, bus, catalog, profiling, ruleset)
    knowledge = KnowledgeService(index, clock, embeddings)
    recommendations = RecommendationService(store, bus, catalog, profiling, suitability, knowledge, sessions, weights)
    audit = AuditService(audit_log)
    bus.subscribe(audit.on_event)  # jedes Domain Event landet in der Hash-Kette
    documentation = DocumentationService(sessions, profiling, suitability, recommendations, audit, clock)

    c = Container(settings=settings, clock=clock, bus=bus, catalog=catalog, profiling=profiling,
                  suitability=suitability, recommendations=recommendations, knowledge=knowledge,
                  sessions=sessions, audit=audit, documentation=documentation, uow=uow, idempotency=idempotency,
                  pool=pool, memory=memory)
    await c.seed()
    return c
