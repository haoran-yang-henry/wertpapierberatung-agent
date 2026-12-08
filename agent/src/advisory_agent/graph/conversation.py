"""Bounded conversation context read from the current LangGraph checkpoint."""

from __future__ import annotations

import json
import re

from langchain_core.messages import AIMessage, HumanMessage

from advisory_agent.graph.state import AdvisoryState
from advisory_agent.guards import inspect_input, references_other_customer

_OTHER = re.compile(
    r"(?:und\s+|was ist mit\s+|wie sieht es mit\s+|und wie sieht es mit\s+)?"
    r"(?:das|der|die|dem|den)\s+andere[nm]?(?:\s+(?:produkt|fonds|etf))?(?:\s+aus)?"
    r"|(?:what about|and)\s+the other(?:\s+(?:one|product))?|(?:那|那么|那就)?另一个(?:呢|怎么样)?",
    re.IGNORECASE,
)
_WHY = re.compile(r"(?:und\s+)?(?:warum|wieso|weshalb)(?:\s+nicht)?|why(?:\s+not)?|为什么(?:呢)?", re.IGNORECASE)


def follow_up_products(state: AdvisoryState, text: str) -> list[str] | None:
    """None: normal routing. Empty list: the explicit reference is ambiguous."""
    wording = text.strip().rstrip("?!.？！。 ")
    focus = state.get("focused_products") or []
    if _WHY.fullmatch(wording) and focus:
        return focus
    if not _OTHER.fullmatch(wording):
        return None
    candidates = (state.get("recommendation") or {}).get("candidates", [])
    pair = [item["product_id"] for item in candidates]
    if len(pair) == 2 and len(focus) == 1 and focus[0] in pair:
        return [pid for pid in pair if pid != focus[0]]
    return []


def conversation_prompt(state: AdvisoryState, text: str) -> str:
    messages = [m for m in state.get("messages", []) if isinstance(m, (HumanMessage, AIMessage))]
    previous = messages[:-1][-8:]
    history = []
    for message in previous:
        checked = inspect_input(message.text)
        if "INJECTION_SUSPECTED" in checked.flags or references_other_customer(checked.text, state.get("client_id")):
            continue
        if checked.text:
            history.append({"role": "advisor" if isinstance(message, HumanMessage) else "assistant", "text": checked.text[:800]})

    recommendation = state.get("recommendation") or {}
    candidates = [item["product_name"] for item in recommendation.get("candidates", [])]
    assessments = dict(state.get("assessments") or {})
    standalone = (state.get("standalone_assessment") or {}).get("assessment")
    if standalone and standalone["profile_version"] == (state.get("profile") or {}).get("version"):
        assessments[standalone["product_id"]] = standalone
    references = (state.get("router") or {}).get("product_ids") or state.get("focused_products") or []
    products = [assessments[pid]["product_name"] for pid in references
                if pid in assessments]
    return json.dumps({"message": text, "history": history, "candidate_names": candidates,
                       "referenced_products": products}, ensure_ascii=False)
