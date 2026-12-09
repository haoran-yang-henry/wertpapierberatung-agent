"""MCP-Server „advisory-core“: lesende Funktionen der Advisory-Core-REST-API als MCP-Tools.

- Nur lesende Tools (``readOnlyHint``). Fachentscheidungen und Schreibzugriffe (Prüfen, Vorschlagen, Bestätigen)
  bleiben im deterministischen Ablauf des Agenten, mit Idempotency-Key und Beraterbestätigung.
- Sitzungsbindung über ``_meta`` (``SESSION_META``): Die Sitzung setzt der Agent bei jedem Aufruf, nicht das Modell.
  Alle Tools liefern nur Daten dieser Sitzung und des aktuellen Profils.
- Der Server kennt nur die REST-API des Core (Import-Vertrag), keine Core-Interna und kein KI-Framework.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from starlette.requests import Request
from starlette.responses import JSONResponse

SESSION_META = "advisory.example/session-id"  # Protokollvertrag mit dem Agenten (dort gleichnamige Konstante)
READ_ONLY = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False)
STATUS_DE = {"SUITABLE": "geeignet", "NOT_SUITABLE": "nicht geeignet", "REVIEW_REQUIRED": "manuell zu prüfen"}
PROFILE_FIELDS = ("version", "client_category", "knowledge_level", "knowledge", "objectives", "risk_class",
                  "horizon_years", "loss_capacity_eur", "sustainability_pref", "confirmed_at")
INSTRUCTIONS = (
    "Lesender Zugriff auf eine Wertpapierberatungssitzung: Kundenprofil, Prüfergebnisse je Regel mit Fundstelle, "
    "Empfehlung, Prüfregeln und Regelwerkstexte. Die Tools entscheiden nichts und ändern nichts. "
    f"Jeder Aufruf braucht die Sitzung in _meta[{SESSION_META!r}]."
)


def _json(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False)


class CoreApi:
    """Dünner Client für die REST-API des Advisory Core (``…/api/v1``)."""

    def __init__(self, http: httpx.AsyncClient) -> None:
        self.http = http

    async def get(self, path: str, **params: Any) -> Any:
        response = await self.http.get(path, params=params or None)
        if response.status_code == 404:
            raise ToolError(response.json().get("detail") or "Nicht gefunden")
        response.raise_for_status()
        return response.json()

    async def post(self, path: str, body: dict[str, Any]) -> Any:
        response = await self.http.post(path, json=body)
        response.raise_for_status()
        return response.json()


def create_server(core: httpx.AsyncClient | None = None, *, core_url: str = "http://localhost:8000") -> MCPServer:
    """``core``: vorkonfigurierter HTTP-Client (Tests: ASGI-Transport auf den Core in-process)."""
    api = CoreApi(core or httpx.AsyncClient(base_url=f"{core_url.rstrip('/')}/api/v1", timeout=10))
    mcp = MCPServer("advisory-core", title="Advisory Core (lesend)", instructions=INSTRUCTIONS, version="1.0.0")

    async def scope(ctx: Context) -> tuple[dict[str, Any], dict[str, Any]]:
        """Sitzung aus ``_meta`` → (Sitzung, Profilansicht mit Validierung)."""
        session_id = (ctx.request_context.meta or {}).get(SESSION_META)
        if not session_id:
            raise ToolError(f"Keine Beratungssitzung gebunden (_meta[{SESSION_META!r}] fehlt)")
        session = await api.get(f"/advisory-sessions/{session_id}")
        return session, await api.get(f"/clients/{session['client_id']}/profile")

    @mcp.tool(annotations=READ_ONLY)
    async def get_profile_summary(ctx: Context) -> str:
        """Pseudonymisiertes Kundenprofil dieser Sitzung (aktuelle Version) mit Validierungsstatus V-01…V-04."""
        _, view = await scope(ctx)
        profile, validation = view["profile"], view["validation"]
        return _json({**{k: profile.get(k) for k in PROFILE_FIELDS},
                      "validation": {"status": validation["status"],
                                     "findings": [{k: f.get(k) for k in ("check_id", "severity", "message")}
                                                  for f in validation.get("findings", [])]}})

    @mcp.tool(annotations=READ_ONLY)
    async def get_assessment(product_ref: str, ctx: Context) -> str:
        """Prüfergebnis eines Produkts in dieser Sitzung zum aktuellen Profil: Status und jede Regel mit Ist/Soll
        und Fundstelle."""
        session, view = await scope(ctx)
        resolved = await api.get("/products/resolve", ref=product_ref)
        if resolved["status"] != "MATCH":
            return _json({"error": f"Produkt „{product_ref}“ nicht eindeutig", "candidates": resolved["candidates"]})
        version = view["profile"]["version"]
        matches = [a for a in await api.get("/suitability/assessments", session_id=session["id"])
                   if a["product_id"] == resolved["product_id"] and a["profile_version"] == version]
        if not matches:
            return _json({"error": "Für dieses Produkt liegt in dieser Sitzung keine Prüfung zum aktuellen Profil "
                                   f"(v{version}) vor."})
        a = matches[-1]
        return _json({"assessment_id": a["id"], "product": a["product_name"], "status": STATUS_DE[a["status"]],
                      "profile_version": a["profile_version"], "ruleset_version": a["ruleset_version"],
                      "criteria": [{k: c[k] for k in ("rule_id", "criterion", "outcome", "detail", "reference")}
                                   for c in a["criteria"]]})

    @mcp.tool(annotations=READ_ONLY)
    async def get_recommendation(ctx: Context) -> str:
        """Empfehlung dieser Sitzung zum aktuellen Profil: Kandidaten mit Fit-Score, Ausschlüsse mit Regeln, Prüffälle."""
        session, view = await scope(ctx)
        version = view["profile"]["version"]
        recs = await api.get("/recommendations", session_id=session["id"])
        current = [r for r in recs if r["profile_version"] == version]
        if not current:
            older = (f" Die letzte Empfehlung bezog sich auf Profil v{recs[-1]['profile_version']} und gilt nicht mehr."
                     if recs else "")
            return _json({"error": f"Für das aktuelle Profil (v{version}) liegt in dieser Sitzung keine Empfehlung vor.{older}"})
        r = current[-1]
        return _json({
            "id": r["id"], "status": r["status"], "profile_version": r["profile_version"],
            "requested_themes": r["requested_themes"],
            "candidates": [{"rank": c["rank"], "product_name": c["product_name"], "fit": c["fit"]} for c in r["candidates"]],
            "excluded": [{"product_name": e["product_name"],
                          "rules": [f"{x['rule_id']} {x['criterion']} ({x['detail']})" for x in e["failed_rules"]]}
                         for e in r["excluded"]],
            "review_required": [{"product_name": x["product_name"], "reason": x["reason"]} for x in r["review_required"]],
        })

    @mcp.tool(annotations=READ_ONLY)
    async def get_rules(ctx: Context) -> str:
        """Prüfregeln des gültigen Regelwerks: Regel-ID, Kriterium und Fundstelle – nicht das Ergebnis für diesen Kunden."""
        await scope(ctx)
        ruleset = await api.get("/suitability/rulesets/current")
        rules = [*ruleset["rules"], *ruleset.get("portfolio_rules", [])]
        return _json({"ruleset": f"{ruleset['id']}@{ruleset['version']}", "valid_from": ruleset.get("valid_from"),
                      "rules": [{"rule_id": r["id"], "criterion": r["criterion"], "reference": r["reference"]} for r in rules],
                      "aggregation": ruleset.get("aggregation")})

    @mcp.tool(annotations=READ_ONLY)
    async def search_regulations(query: str, ctx: Context) -> str:
        """Fundstellen im Regelwerk (DelVO 2017/565, MiFID II, WpHG, ESMA, interne Richtlinie) zu einer Frage."""
        await scope(ctx)
        hits = await api.post("/regulations/search", {"query": query, "limit": 3})
        return _json([{k: h[k] for k in ("source", "locator", "title", "text")} for h in hits])

    @mcp.tool(annotations=READ_ONLY)
    async def search_products(query: str, ctx: Context) -> str:
        """Auszüge aus Produktdokumenten (Factsheets) zu einer Frage."""
        await scope(ctx)
        hits = await api.post("/products/search", {"query": query, "limit": 3})
        return _json([{k: h[k] for k in ("source", "locator", "text")} for h in hits])

    @mcp.custom_route("/health", methods=["GET"])
    async def health(_: Request) -> JSONResponse:
        return JSONResponse({"status": "ok", "server": "advisory-core", "tools": [t.name for t in await mcp.list_tools()]})

    return mcp
