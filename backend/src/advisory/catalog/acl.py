"""Anti-Corruption Layer: übersetzt EMT-ähnliche Emittentendaten in das fachliche Zielmarkt-Modell.

EMT-Konvention: Y = positiver Zielmarkt, N = negativer Zielmarkt, Neutral = nicht adressiert.
"""

from __future__ import annotations

from typing import Any

from advisory.catalog.domain import TargetMarket
from advisory.shared.kernel import KNOWLEDGE_LEVELS

_CLIENT_TYPES = {"01010_Investor_Type_Retail": "Privatkunde", "01020_Investor_Type_Professional": "Professioneller Kunde"}
_KNOWLEDGE = {"02010_Basic_Investor": "Basis", "02020_Informed_Investor": "Erweitert", "02030_Advanced_Investor": "Experte"}
_OBJECTIVES = {
    "05010_Return_Profile_Preservation": "Kapitalerhalt",
    "05020_Return_Profile_Growth": "Vermögensaufbau",
    "05030_Return_Profile_Income": "Ertrag",
    "05040_Return_Profile_Pension": "Altersvorsorge",
}


def target_market_from_emt(record: dict[str, Any]) -> TargetMarket:
    levels = [lvl for key, lvl in _KNOWLEDGE.items() if record.get(key) == "Y"]
    knowledge_min = min(levels, key=KNOWLEDGE_LEVELS.index) if levels else "Experte"
    return TargetMarket(
        client_types=[label for key, label in _CLIENT_TYPES.items() if record.get(key) == "Y"],
        knowledge_min=knowledge_min,
        objectives=[label for key, label in _OBJECTIVES.items() if record.get(key) == "Y"],
        negative_objectives=[label for key, label in _OBJECTIVES.items() if record.get(key) == "N"],
        source=f"EMT {record.get('00010_EMT_Version', '?')}",
    )


def target_markets_by_isin(emt: dict[str, Any]) -> dict[str, TargetMarket]:
    return {r["00030_Financial_Instrument_Identifying_Data"]: target_market_from_emt(r) for r in emt.get("records", [])}
