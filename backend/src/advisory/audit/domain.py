"""Audit (Generic Subdomain): fachliche Ereignisse in einer SHA-256-Hash-Kette.

hash_n = SHA-256(hash_{n-1} ‖ canonical_json(body_n)), Genesis = 64 × "0".
Getrennt von Langfuse: Audit ist der fachliche Nachweis, Langfuse das technische Tracing.
"""

from __future__ import annotations

from typing import Any

from advisory.shared.kernel import canonical_json, sha256_hex

GENESIS = "0" * 64

AGENT_EVENT_TYPES = frozenset({
    "AGENT_RUN_STARTED", "AGENT_ROUTED", "AGENT_RUN_COMPLETED", "AGENT_RUN_FAILED", "GUARD_BLOCKED",
    "QUESTION_ANSWERED", "INJECTION_SUSPECTED", "EXPLANATION_GENERATED", "HITL_REQUESTED", "HITL_DECIDED",
    "PII_REDACTED",
})


def chain_hash(prev_hash: str, body: dict[str, Any]) -> str:
    return sha256_hex(prev_hash + canonical_json(body))


def verify_chain(records: list[dict[str, Any]]) -> dict[str, Any]:
    prev = GENESIS
    for r in records:
        if r["prev_hash"] != prev or chain_hash(prev, r["body"]) != r["hash"]:
            return {"valid": False, "count": len(records), "broken_at_seq": r["seq"]}
        prev = r["hash"]
    return {"valid": True, "count": len(records), "head_hash": prev}
