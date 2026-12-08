"""Client für einen lokalen BGE-M3-Dienst mit TEI /embed-Schnittstelle."""

from __future__ import annotations

import asyncio
import json
import math
from urllib.request import Request, urlopen

BGE_M3_DIMENSIONS = 1024


class BgeM3Embeddings:
    def __init__(self, url: str) -> None:
        self._url = url

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return await asyncio.to_thread(self._request, texts)

    def _request(self, texts: list[str]) -> list[list[float]]:
        request = Request(self._url, data=json.dumps({"inputs": texts}).encode(),
                          headers={"Content-Type": "application/json"})
        with urlopen(request, timeout=5) as reply:
            rows = json.load(reply)
        if not isinstance(rows, list) or len(rows) != len(texts):
            raise ValueError("Embedding-Dienst hat eine unerwartete Anzahl von Vektoren geliefert")
        vectors = []
        for row in rows:
            if not isinstance(row, list) or len(row) != BGE_M3_DIMENSIONS:
                raise ValueError("Unerwartete BGE-M3-Vektordimension")
            vector = [float(value) for value in row]
            norm = math.hypot(*vector)
            if not math.isfinite(norm) or norm == 0:
                raise ValueError("Embedding-Dienst hat einen ungültigen Vektor geliefert")
            vectors.append([value / norm for value in vector])
        return vectors
