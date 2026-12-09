# KI-Wertpapierberatung · Prototyp

Berater-Cockpit für die Anlageberatung: Ein KI-Agent (LangGraph, Claude) begleitet Kundenanalyse, Geeignetheitsprüfung
und Empfehlung. Über die Geeignetheit entscheidet ein versioniertes Regelwerk im Advisory Core, nicht das Modell. Die KI
recherchiert, extrahiert und erklärt; der Berater bestätigt. Jeder fachliche Schritt landet in einer Hash-Kette.

> Prototyp mit synthetischen Kunden-, Produkt- und Regelwerksdaten. Keine Anlageberatung, kein Produktivsystem.

## Funktionen

| Bereich | Was passiert | KI oder Regel |
|---|---|---|
| F01 Kundenanalyse | Gesprächsnotiz → Profilfelder mit wörtlichem Beleg; Abweichungen entscheidet der Berater; Validierung V-01–V-04 → neue Profilversion | KI extrahiert, Core gleicht ab |
| F02 Geeignetheit | Regeln R-01–R-07 je Produkt mit Fundstelle (z. B. DelVO 2017/565 Art. 54); Einzelprüfung mit Freigabe durch den Berater | Regelwerk (deterministisch) |
| F03 Empfehlung | Nur geeignete Produkte, Fit-Score ohne Provisionen; Begründung als gekennzeichneter KI-Entwurf mit Guards (G-01–G-05), sonst Vorlage; Auswahl → Nachprüfung mit konkreten Beträgen und Portfolioregel R-03P | Regelwerk; KI formuliert |
| Rückfragen | „Warum nicht …?“ – Q&A-Agent mit Lese-Tools über MCP; Zitat-Guard prüft Regel-IDs und Fundstellen | KI, nur lesend |
| Beratungsdokumentation | Ein Klick im Cockpit („Dokumentation“) lädt die Sitzung als HTML-Dokument herunter: Profil, Prüfungen mit Fundstellen, Empfehlung und Begründung, Freigaben, Audit-Trail; im Browser als PDF druckbar | Core (deterministisch) |
| Transparenz | Ablauf je Schritt, LangGraph-Pfad je Turn, Architektur mit Live-Status, Audit-Trail; Traces in Langfuse (optional) | – |
| Sprache | Oberfläche und Agent-Antworten Deutsch oder Englisch (`DE` / `EN` oben rechts); Fachdokumente bleiben deutsch | – |

## Architektur

```mermaid
flowchart LR
  UI["Berater-Cockpit<br/>(Browser)"] -->|REST + SSE| Agent["Agent Service :8100<br/>LangGraph · FastAPI"]
  Agent -->|REST| Core["Advisory Core :8000<br/>FastAPI · DDD · Regelwerk · Audit"]
  Agent -->|MCP, nur lesend| MCP["MCP-Server advisory-core :8200"]
  MCP -->|REST| Core
  Agent -->|Messages API| LLM["Claude (Anthropic API)"]
  Agent -.->|Traces| LF["Langfuse (optional)"]
  Core --> PG[("PostgreSQL")]
  Agent -->|Checkpoints| PG
```

Leitplanken:

- **Regeln entscheiden, die KI erklärt.** Geeignetheit, Ranking und Portfolioprüfung rechnet der Core mit einem
  versionierten Regelwerk (Prüfsumme je Prüfung). Ohne LLM laufen Schlüsselwort-Routing und Vorlagen.
- **Kein Schreibzugriff für das Modell.** Der Q&A-Agent nutzt nur Lese-Tools des MCP-Servers; schreibende Schritte führt
  der Agent erst nach der Freigabe des Beraters aus (`interrupt()` für Profiländerungen, Auswahl und Prüfergebnis).
- **Nachvollziehbar.** Jedes Domain Event steht in einer SHA-256-Hash-Kette; Idempotency-Keys machen Schreibzugriffe
  genau einmal wirksam, auch nach Abbruch und Wiederaufnahme eines Laufs.
- **Entkoppelt.** Der Agent spricht mit dem Core nur über REST, der Core kennt keine KI-Frameworks; `import-linter`
  prüft vier solche Verträge.

## Schnellstart

Voraussetzungen: Python ≥ 3.12 mit [uv](https://docs.astral.sh/uv/), Docker (PostgreSQL), Node.js 22 nur für die E2E-Tests.

```bash
cp .env.example .env   # ANTHROPIC_API_KEY eintragen; leer = Offline-Modus mit Vorlagen
uv sync
make dev               # PostgreSQL (Docker), Core :8000, MCP-Server :8200, Agent :8100
```

Dann <http://localhost:8100> öffnen. `make reset` setzt die Demo-Daten zurück.

Ohne Docker: in `.env` `CORE_STORAGE=memory` und `AGENT_CHECKPOINTER=memory` setzen und `make core`, `make mcp` und
`make agent` in drei Terminals starten (Daten nur im Speicher).

Modelle: Claude Haiku für das Routing, Claude Sonnet für Extraktion, Begründung und Rückfragen; Prompts sind versioniert
(`agent/src/advisory_agent/prompts/`, Zuordnung in `llm.py`).

## Demo-Ablauf (Kunde 1024)

1. Kunde 1024 öffnen: Profil v3 ist validiert, Anlagebetrag 50.000 €.
2. „+“ → „Gesprächsnotiz anhängen“ → „Beispielnotiz laden“ → „Notiz auswerten“: Änderungen mit Beleg, Konflikt beim
   Anlagehorizont → Berater entscheidet → Profil v4.
3. „Welche Produkte passen?“: vier Produkte geprüft – Nachhaltigkeitsfonds A (Fit 0,805) und Mischfonds B (0,530)
   geeignet, Technologie-ETF C nicht geeignet (R-01, R-07), Anleihefonds D zur manuellen Prüfung (R-05); dazu die
   Begründung.
4. „Warum ist Technologie-ETF C nicht geeignet?“: Antwort mit Regel-IDs und Fundstellen.
5. „Auswahl erfassen …“ → Beträge bestätigen → Nachprüfung mit konkreten Beträgen und Portfolioregel R-03P.
6. Audit-Tab: Hash-Kette prüfen. „Dokumentation“ lädt die Beratungsdokumentation der Sitzung herunter.

Kunde 2048 zeigt den Negativfall: Das Profil ist älter als 24 Monate (V-02), Prüfung und Empfehlung sind gesperrt, bis
der Berater es mit dem Kunden aktualisiert.

## Tests

```bash
make check     # pytest (Core, Agent, MCP-Server) + import-linter
make test-pg   # zusätzlich die Postgres-Integration; vorher make db-up
npm ci && npx playwright install chromium
make e2e       # Playwright: startet Core, MCP-Server und Agent selbst (Speicher-Modus, ohne LLM),
               # dazu die Deployment-Variante: Seite auf eigener Herkunft, Agent mit Zugangscode und CORS
```

Die CI (GitHub Actions) führt `uv sync --locked`, `make check` und `make e2e` gegen PostgreSQL aus.

## Projektstruktur

```text
backend/     Advisory Core (DDD): profiling (F01), suitability (F02), recommendation (F03), documentation,
             audit, knowledge, sessions; Regelwerk und Demo-Daten in src/advisory/data
mcp-server/  MCP-Server „advisory-core“: sechs Lese-Tools über die REST-API des Core
agent/       Agent Service: LangGraph-Graph, Prompts, Guards, SSE-API und Berater-Cockpit (static/)
e2e/         Playwright-Tests, Agent mit Fehlerinjektion für die Durability-Tests
infra/       docker-compose: PostgreSQL mit pgvector
scripts/     lokaler Start (dev.sh), Container-Start, Deployment (deploy-gcp.sh), Build für GitHub Pages
```

API-Dokumentation des Core: <http://localhost:8000/docs>. Die Beratungsdokumentation gibt es auch direkt per
`GET /api/v1/advisory-sessions/{id}/documentation`.

## Deployment (Cloud Run + GitHub Pages)

```mermaid
flowchart LR
  Pages["GitHub Pages<br/>Oberfläche (statisch)"] -->|REST + SSE · Zugangscode| Agent
  subgraph Run["Cloud Run · ein Container, eine Instanz"]
    Agent["Agent Service :8080<br/>API + Oberfläche"] --> Core["Advisory Core :8000"]
    Agent --> MCP["MCP-Server :8200"] --> Core
  end
  Agent -->|Messages API| LLM["Claude (Anthropic API)"]
  SM[("Secret Manager<br/>API-Schlüssel, Zugangscode")] -.-> Run
```

- **Ein Container** (`Dockerfile`, `scripts/cloudrun-start.sh`): Core und MCP-Server laufen nur auf localhost, der
  Agent Service liefert API und Oberfläche. Die Daten liegen im Speicher, es gibt höchstens eine Instanz. Nach einem
  Neustart (neues Deployment oder etwa 15 Minuten ohne Anfragen) beginnt die Demo wieder beim Ausgangsstand. Für
  dauerhafte Daten: Cloud SQL (Postgres mit pgvector) und `CORE_STORAGE`/`AGENT_CHECKPOINTER=postgres`.
- **Zugangscode:** Jeder Aufruf unter `/agent/` braucht den Header `X-Access-Code`. Die Oberfläche fragt einmal danach
  und merkt ihn sich im Browser. Offen sind nur die Oberfläche, `/health` und `/agent/config`.
- **Getrennte Oberfläche:** `static/config.js` enthält die URL des Agent Service (leer = gleicher Ursprung).
  `scripts/build-pages.sh` baut daraus die Seite für GitHub Pages; der Agent erlaubt diesen Ursprung per CORS
  (`CORS_ORIGINS`).

Backend, einmalig und für jede neue Version:

```bash
gcloud auth login && gcloud config set project <projekt-id>
scripts/deploy-gcp.sh   # baut das Image mit Docker, legt fehlende Ressourcen an, deployt nach europe-west1
```

Das Skript legt nur an, was fehlt: das Artifact-Registry-Repository `advisory`, das Dienstkonto
`advisory-prototype-run` (darf nur die beiden Secrets lesen) und die Secrets `advisory-prototype-anthropic-api-key`
(aus `.env`) und `advisory-prototype-access-code` (zufällig, wird beim ersten Lauf einmal ausgegeben). Neuer
Zugangscode: `printf '%s' '<code>' | gcloud secrets versions add advisory-prototype-access-code --data-file=-`, danach
das Skript erneut ausführen.

Oberfläche auf GitHub Pages, einmalig:

1. Repository öffentlich (GitHub Free) und unter Settings → Pages als Source „GitHub Actions“ wählen.
2. `gh variable set AGENT_API_URL --body "<URL aus der Ausgabe des Skripts>"`
3. `gh workflow run pages.yml`. Danach baut jeder Push auf `main`, der die Oberfläche ändert, die Seite neu.

Die Seite liegt dann unter `https://<owner>.github.io/<repo>/`; dieselbe Oberfläche gibt es auch unter der
Cloud-Run-URL. Ohne Anfragen läuft keine Instanz; Kosten entstehen für die Laufzeit der Instanz und die
Modellaufrufe. Ein Ausgabenlimit in der Anthropic Console begrenzt die Modellkosten.

Lokal ausprobieren, ohne Modellaufrufe:

```bash
docker build -t advisory-prototype . && docker run --rm -p 8080:8080 -e LLM_OFFLINE=true -e ACCESS_CODE=test \
  -e 'CORS_ORIGINS=["http://localhost:8081"]' advisory-prototype
scripts/build-pages.sh /tmp/pages http://localhost:8080 && python3 -m http.server 8081 --directory /tmp/pages
```

## Grenzen des Prototyps

- Synthetische Daten, vereinfachtes Regelwerk; keine Transaktions- und Bestandsdaten.
- Keine Anmeldung und kein Rollenmodell (im Deployment nur ein gemeinsamer Zugangscode); der Berater ist fest `B-001`.
- Das LLM läuft über die Anthropic API; im Zielbild über ein Gateway in einer freigegebenen Umgebung.
- Vektorsuche nur mit konfiguriertem Embedding-Dienst (`EMBEDDINGS_URL`), sonst Volltext- und lexikalische Suche.
- Die Beratungsdokumentation ist ein HTML-Export; Archivierung und elektronische Signatur fehlen.
