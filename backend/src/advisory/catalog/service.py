from __future__ import annotations

import json
from pathlib import Path

from advisory.catalog.acl import target_markets_by_isin
from advisory.catalog.domain import Product, ProductCatalog


def load_catalog(data_dir: Path) -> ProductCatalog:
    products = json.loads((data_dir / "products.json").read_text(encoding="utf-8"))["products"]
    tms = target_markets_by_isin(json.loads((data_dir / "target_markets.json").read_text(encoding="utf-8")))
    return ProductCatalog([Product(**p, target_market=tms.get(p["isin"])) for p in products])
