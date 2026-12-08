"""Knowledge: lexikalische Suche über Regelwerk und Produktdokumente.

Prototyp: Postgres-Volltext (german) + Präfix-Lexikalik, fusioniert per Reciprocal Rank Fusion.
Zielbild (Spec §5.5): pgvector-Embeddings + Volltext.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

_STOP = {"der", "die", "das", "und", "oder", "ein", "eine", "einen", "zur", "zum", "mit", "von", "für", "auf", "ist",
         "sind", "den", "dem", "des", "bei", "nicht", "nach", "wie", "was", "warum", "welche", "welcher", "sagt",
         "kunde", "kunden", "produkt", "produkte", "the", "and"}


class KnowledgeChunk(BaseModel):
    id: str = Field(min_length=1, max_length=160)
    kind: Literal["regulation", "product"]
    source: str = Field(min_length=1)
    locator: str = Field(min_length=1)
    title: str = Field(min_length=1)
    text: str = Field(min_length=1)
    product_id: str | None = None
    version: str = Field(default="demo-1", min_length=1)
    valid_from: date | None = None
    valid_until: date | None = None

    @model_validator(mode="after")
    def valid_metadata(self) -> KnowledgeChunk:
        if self.valid_from and self.valid_until and self.valid_until <= self.valid_from:
            raise ValueError("valid_until muss nach valid_from liegen")
        if (self.kind == "product") != bool(self.product_id):
            raise ValueError("Nur Produktdokumente benötigen eine product_id")
        return self


def active_on(chunk: dict[str, Any], as_of: date) -> bool:
    day = as_of.isoformat()
    start, end = chunk.get("valid_from"), chunk.get("valid_until")
    return (start is None or start <= day) and (end is None or day < end)


def tokens(text: str) -> list[str]:
    words = re.findall(r"[a-zäöüß0-9]+", text.lower())
    return [w[:6] for w in words if len(w) >= 3 and w not in _STOP]  # Präfix als grobes Stemming


class LexicalIndex:
    def __init__(self) -> None:
        self._docs: dict[str, dict[str, Any]] = {}
        self._tf: dict[str, Counter[str]] = {}
        self._df: Counter[str] = Counter()

    def add(self, chunk: dict[str, Any]) -> None:
        if chunk["id"] in self._docs:
            return
        self._docs[chunk["id"]] = chunk
        tf = Counter(tokens(f"{chunk.get('title', '')} {chunk.get('locator', '')} {chunk['text']}"))
        self._tf[chunk["id"]] = tf
        self._df.update(tf.keys())

    def get(self, chunk_id: str) -> dict[str, Any] | None:
        return self._docs.get(chunk_id)

    def __len__(self) -> int:
        return len(self._docs)

    def search(self, query: str, *, kind: str, as_of: date, limit: int = 5,
               product_ids: list[str] | None = None) -> list[dict[str, Any]]:
        q = set(tokens(query))
        n = max(1, len(self._docs))
        scored = []
        for cid, doc in self._docs.items():
            if doc["kind"] != kind or not active_on(doc, as_of) or (product_ids and doc.get("product_id") not in product_ids):
                continue
            tf = self._tf[cid]
            score = sum((1 + math.log(tf[t])) * math.log(1 + n / self._df[t]) for t in q if tf.get(t))
            if score > 0 or product_ids:
                scored.append((score, cid))
        scored.sort(key=lambda x: (-x[0], x[1]))
        return [{**self._docs[cid], "score": round(s, 4)} for s, cid in scored[:limit]]


def rrf(*rankings: list[dict[str, Any]], k: int = 60, limit: int = 5) -> list[dict[str, Any]]:
    scores: dict[str, float] = {}
    docs: dict[str, dict[str, Any]] = {}
    for ranking in rankings:
        for rank, d in enumerate(ranking, start=1):
            scores[d["id"]] = scores.get(d["id"], 0.0) + 1.0 / (k + rank)
            docs.setdefault(d["id"], d)
    ordered = sorted(scores.items(), key=lambda x: -x[1])[:limit]
    return [{**docs[i], "score": round(s, 5)} for i, s in ordered]
