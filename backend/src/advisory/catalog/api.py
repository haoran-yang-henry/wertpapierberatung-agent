from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from advisory.catalog.domain import Product, ResolveResult
from advisory.container import Container
from advisory.deps import container

router = APIRouter(tags=["Catalog"])
C = Annotated[Container, Depends(container)]


@router.get("/products", response_model=list[Product])
async def list_products(c: C) -> list[Product]:
    return c.catalog.list()


@router.get("/products/resolve", response_model=ResolveResult)
async def resolve_product(ref: str, c: C) -> ResolveResult:
    """Deterministische Auflösung einer Produktnennung (Name, Alias, ISIN, Kurzcode)."""
    return c.catalog.resolve(ref)


@router.get("/products/{product_id}", response_model=Product)
async def get_product(product_id: str, c: C) -> Product:
    return c.catalog.get(product_id)
