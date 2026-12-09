# KI-Wertpapierberatung

[English version](README.en.md)

Prototyp eines Berater-Cockpits für die Wertpapierberatung. Ein KI-Agent (LangGraph, Claude) unterstützt den Berater
bei Kundenanalyse, Geeignetheitsprüfung und Empfehlung; ob ein Produkt geeignet ist, berechnet ein versioniertes
Regelwerk.

Kunden, Produkte und Regelwerk sind synthetisch. Der Prototyp ist keine Anlageberatung und kein Produktivsystem.

## Demo

Live: <https://haoran-yang-henry.github.io/wertpapierberatung-agent/> (Zugangscode auf Anfrage). Die Live-Version hält
ihre Daten im Speicher und beginnt nach etwa 15 Minuten ohne Anfragen wieder beim Ausgangsstand. Wie sie auf Cloud Run
und GitHub Pages läuft, steht in [docs/deployment.md](docs/deployment.md).

Ein Durchgang mit Kunde 1024 (Profil v3, validiert, Anlagebetrag 50.000 €):

1. Im Menü **+** den Punkt **Gesprächsnotiz anhängen** wählen, dann **Beispielnotiz laden** und **Notiz auswerten**.
   Der Agent zeigt die Änderungen mit Beleg. Beim Anlagehorizont gibt es einen Konflikt, den der Berater entscheidet;
   danach gilt Profil v4.
2. „Welche Produkte passen?“ fragen. Von vier Produkten sind Nachhaltigkeitsfonds A (Fit 0,805) und Mischfonds B
   (0,530) geeignet, Technologie-ETF C ist nicht geeignet (R-01, R-07), und Anleihefonds D muss manuell geprüft werden
   (R-05). Darunter steht die Begründung.
3. „Warum ist Technologie-ETF C nicht geeignet?“ fragen. Die Antwort nennt Regel-IDs und Fundstellen.
4. **Auswahl erfassen …** wählen und die Beträge bestätigen. Der Core prüft die Auswahl dann noch einmal mit den
   konkreten Beträgen und der Portfolioregel R-03P.
5. Der Tab **Audit** zeigt die Ereignisse der Sitzung und ob die Hash-Kette intakt ist. **Dokumentation** lädt die
   Beratungsdokumentation der Sitzung herunter.

Kunde 2048 zeigt den Negativfall: Sein Profil ist älter als 24 Monate (V-02). Prüfung und Empfehlung bleiben gesperrt,
bis der Berater das Profil mit dem Kunden aktualisiert hat.

## Lokal starten

Voraussetzungen: Python 3.12 oder neuer mit [uv](https://docs.astral.sh/uv/), Docker für PostgreSQL und Node.js 22,
das nur die E2E-Tests brauchen.

```bash
cp .env.example .env   # ANTHROPIC_API_KEY eintragen; ohne Schlüssel arbeitet der Agent offline mit Vorlagen
uv sync
make dev               # PostgreSQL (Docker), Core :8000, MCP-Server :8200, Agent :8100
```

Dann <http://localhost:8100> öffnen. `make reset` setzt die Demo-Daten zurück.

Ohne Docker: in `.env` `CORE_STORAGE=memory` und `AGENT_CHECKPOINTER=memory` setzen und `make core`, `make mcp` und
`make agent` in je einem Terminal starten. Die Daten liegen dann nur im Speicher.

Claude Haiku übernimmt das Routing, Claude Sonnet Extraktion, Begründung und Rückfragen. Die Prompts sind versioniert
(`agent/src/advisory_agent/prompts/`, Zuordnung in `llm.py`).

## Funktionen

- **Kundenanalyse (F01):** Der Agent liest Profilfelder aus einer Gesprächsnotiz und belegt jedes mit einem wörtlichen
  Zitat. Den Abgleich mit dem bestehenden Profil macht der Core, bei Abweichungen entscheidet der Berater. Nach der
  Validierung (V-01 bis V-04) entsteht eine neue Profilversion.
- **Geeignetheit (F02):** Die Regeln R-01 bis R-07 prüfen jedes Produkt deterministisch und nennen ihre Fundstelle,
  etwa DelVO 2017/565 Art. 54. Ein einzelnes Produkt lässt sich auch gesondert prüfen; das Ergebnis gibt der Berater
  frei.
- **Empfehlung (F03):** Empfohlen werden nur geeignete Produkte, sortiert nach einem Fit-Score ohne Provisionen. Die
  Begründung schreibt das Modell als gekennzeichneten Entwurf, den fünf Guards (G-01 bis G-05) prüfen. Ist kein Modell
  verfügbar oder besteht der Entwurf die Guards auch im zweiten Versuch nicht, kommt sie aus einer Vorlage. Nach der
  Auswahl prüft der Core noch einmal mit konkreten Beträgen und der Portfolioregel R-03P.
- **Rückfragen:** Fragen wie „Warum nicht …?“ beantwortet ein Q&A-Agent, der über MCP nur lesen kann. Ein Zitat-Guard
  prüft die genannten Regel-IDs und Fundstellen.
- **Beratungsdokumentation:** Ein Klick auf **Dokumentation** lädt die Sitzung als HTML-Datei herunter, mit Profil,
  Prüfungen samt Fundstellen, Empfehlung und Begründung, Freigaben und Audit-Trail. Als PDF druckt man sie aus dem
  Browser.
- **Transparenz:** Tabs zeigen den Ablauf je Schritt, den LangGraph-Pfad je Turn, die Architektur mit Live-Status und
  den Audit-Trail. Traces gehen optional an Langfuse.
- **Sprache:** Oberfläche und Antworten des Agents gibt es auf Deutsch und Englisch (**DE**/**EN** oben rechts).
  Fachdokumente bleiben deutsch.

## Aufbau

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

- Geeignetheit, Ranking und Portfolioprüfung rechnet der Core mit dem versionierten Regelwerk und speichert zu jeder
  Prüfung dessen Prüfsumme. Ohne Modell routet der Agent über Schlüsselwörter, und die Texte kommen aus Vorlagen.
- Das Modell hat keinen Schreibzugriff. Der Q&A-Agent nutzt nur die Lese-Tools des MCP-Servers; Profiländerungen,
  Auswahl und Prüfergebnis schreibt der Agent erst nach der Freigabe des Beraters (`interrupt()`).
- Jedes Domain Event steht in einer SHA-256-Hash-Kette. Idempotency-Keys sorgen dafür, dass ein Schreibzugriff genau
  einmal wirkt, auch wenn ein Lauf abbricht und wieder aufgenommen wird.
- Der Agent spricht mit dem Core nur über REST, und der Core kennt keine KI-Frameworks. `import-linter` prüft vier
  solche Verträge.

```text
backend/     Advisory Core (DDD): profiling (F01), suitability (F02), recommendation (F03), documentation,
             audit, knowledge, sessions; Regelwerk und Demo-Daten in src/advisory/data
mcp-server/  MCP-Server „advisory-core“ mit sechs Lese-Tools über die REST-API des Core
agent/       Agent Service: LangGraph-Graph, Prompts, Guards, SSE-API und das Cockpit (static/)
e2e/         Playwright-Tests und ein Agent mit Fehlerinjektion für die Durability-Tests
infra/       docker-compose für PostgreSQL mit pgvector
scripts/     lokaler Start (dev.sh), Container-Start, Deployment (deploy-gcp.sh), Build für GitHub Pages
```

Bei laufendem Core liegt die API-Dokumentation unter <http://localhost:8000/docs>. Die Beratungsdokumentation gibt es
auch direkt über `GET /api/v1/advisory-sessions/{id}/documentation`.

## Tests

```bash
make check     # pytest (Core, Agent, MCP-Server) und import-linter
make test-pg   # zusätzlich die Postgres-Integration; vorher make db-up
npm ci && npx playwright install chromium
make e2e       # Playwright; startet Core, MCP-Server und Agent selbst, im Speicher und ohne Modell
```

`make e2e` prüft auch die Deployment-Variante: die Oberfläche auf einem eigenen Ursprung, den Agent mit Zugangscode und
CORS. Die CI (GitHub Actions) führt `uv sync --locked`, `make check` und `make e2e` gegen PostgreSQL aus.

## Grenzen des Prototyps

- Daten und Regelwerk sind synthetisch und vereinfacht; Transaktions- und Bestandsdaten fehlen.
- Es gibt keine Anmeldung und kein Rollenmodell; der Berater ist fest `B-001`. Im Deployment schützt nur ein
  gemeinsamer Zugangscode.
- Das Modell wird über die Anthropic API aufgerufen. Im Zielbild läuft das über ein Gateway in einer freigegebenen
  Umgebung.
- Vektorsuche gibt es nur mit einem konfigurierten Embedding-Dienst (`EMBEDDINGS_URL`), sonst Volltext- und
  lexikalische Suche.
- Die Beratungsdokumentation ist ein HTML-Export; Archivierung und elektronische Signatur fehlen.
