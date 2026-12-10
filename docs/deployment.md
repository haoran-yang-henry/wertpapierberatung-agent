# Deployment

[English version](deployment.en.md)

Das Backend läuft als ein Cloud-Run-Dienst, die Oberfläche als statische Seite auf GitHub Pages.

```mermaid
flowchart LR
  Pages["GitHub Pages<br/>Oberfläche (statisch)"] -->|REST + SSE · Zugangscode| Agent
  subgraph Run["Cloud Run · ein Container, eine Instanz"]
    Agent["Agent Service :8080<br/>API + Oberfläche"] --> Core["Advisory Core :8000"]
    Agent --> MCP["MCP-Server :8200"] --> Core
  end
  Agent -->|Messages API| LLM["Claude (Anthropic API)"]
  Agent -.->|Traces| LF["Langfuse (optional)"]
  SM[("Secret Manager<br/>API-Schlüssel, Zugangscode,<br/>Langfuse-Key")] -.-> Run
```

- Core, MCP-Server und Agent Service laufen in einem Container (`Dockerfile`, `scripts/cloudrun-start.sh`). Core und
  MCP-Server hören nur auf localhost, der Agent Service liefert API und Oberfläche aus.
- Die Daten liegen im Speicher, und es läuft höchstens eine Instanz. Nach einem Neustart, also nach einem neuen
  Deployment oder etwa 15 Minuten ohne Anfragen, beginnt die Demo wieder beim Ausgangsstand. Für dauerhafte Daten
  wären Cloud SQL (Postgres mit pgvector) und `CORE_STORAGE`/`AGENT_CHECKPOINTER=postgres` nötig.
- Jeder Aufruf unter `/agent/` braucht den Header `X-Access-Code`. Die Oberfläche fragt einmal nach dem Code und merkt
  ihn sich im Browser. Ohne Code erreichbar sind nur die Oberfläche, `/health` und `/agent/config`.
- `static/config.js` enthält die URL des Agent Service; leer bedeutet gleicher Ursprung. `scripts/build-pages.sh` baut
  daraus die Seite für GitHub Pages, und der Agent lässt diesen Ursprung per CORS zu (`CORS_ORIGINS`).

## Backend auf Cloud Run

Voraussetzungen: ein GCP-Projekt mit aktivierter Abrechnung, gcloud, Docker und eine `.env` mit `ANTHROPIC_API_KEY`.
`PROJEKT_ID` steht für die ID des GCP-Projekts.

```bash
gcloud auth login
PROJECT=PROJEKT_ID scripts/deploy-gcp.sh
```

Das Skript baut das Image, legt fehlende Ressourcen an und deployt nach europe-west1; für jede neue Version wird es
erneut ausgeführt. Statt `PROJECT=` kann `GCP_PROJECT` in `.env` stehen. Ohne beides nimmt das Skript das
Standardprojekt von gcloud.

Angelegt wird nur, was fehlt:

- das Artifact-Registry-Repository `advisory`,
- das Dienstkonto `advisory-prototype-run`, das nur diese Secrets lesen darf,
- das Secret `advisory-prototype-anthropic-api-key` mit dem Schlüssel aus `.env`,
- das Secret `advisory-prototype-access-code` mit einem zufälligen Zugangscode, den das Skript beim ersten Lauf einmal
  ausgibt,
- das Secret `advisory-prototype-langfuse-secret-key` mit dem Secret Key aus `.env`, wenn Langfuse eingerichtet ist
  (siehe unten).

Einen neuen Zugangscode als neue Version des Secrets speichern und danach das Skript erneut ausführen:

```bash
printf '%s' 'NEUER_CODE' | gcloud secrets versions add advisory-prototype-access-code --data-file=- --project PROJEKT_ID
```

### Monitoring mit Langfuse

Stehen `LANGFUSE_PUBLIC_KEY` und `LANGFUSE_SECRET_KEY` in `.env`, schickt auch die Cloud-Run-Instanz Traces an
Langfuse: ein Trace je Turn des Beraters (Nachricht oder Bestätigung), gruppiert nach Beratungssitzung. Das Skript übernimmt dafür
`LANGFUSE_BASE_URL` aus `.env` und setzt die Umgebung auf `cloudrun`, damit sich die Traces in Langfuse von lokalen
Läufen trennen lassen. Einen anderen Namen setzt `TRACING_ENVIRONMENT=NAME`. Fehlt einer der beiden Schlüssel, bleibt
das Tracing aus.

- Unter jeder Antwort erscheint dann der Link **Langfuse-Trace**. Alle Besucher sehen ihn, öffnen können ihn nur
  Mitglieder des Langfuse-Projekts.
- Die Traces enthalten Gesprächsinhalte und Profildaten. IBAN, E-Mail-Adressen und Telefonnummern werden vorher
  entfernt.
- Einen neuen Secret Key wie den Zugangscode als neue Version von `advisory-prototype-langfuse-secret-key` speichern und
  danach das Skript erneut ausführen.

## Oberfläche auf GitHub Pages

Einmalig:

1. In den Repository-Einstellungen unter **Pages** als Source **GitHub Actions** wählen. Mit GitHub Free geht das nur
   bei einem öffentlichen Repository.
2. Die URL des Agent Service als Repository-Variable setzen. Den passenden Befehl gibt das Skript am Ende aus:
   `gh variable set AGENT_API_URL --body "AGENT_URL"`.
3. `gh workflow run pages.yml` starten.

Danach baut jeder Push auf `main`, der die Oberfläche ändert, die Seite neu. Sie liegt unter
`https://OWNER.github.io/REPO/`; die Cloud-Run-URL liefert dieselbe Oberfläche aus.

## Kosten

Ohne Anfragen läuft keine Instanz. Kosten entstehen für die Laufzeit der Instanz und für die Modellaufrufe. Ein
Ausgabenlimit in der Anthropic Console begrenzt die Modellkosten.

## Lokal ausprobieren

Den Container ohne Modellaufrufe starten:

```bash
docker build -t advisory-prototype .
docker run --rm -p 8080:8080 -e LLM_OFFLINE=true -e ACCESS_CODE=test \
  -e 'CORS_ORIGINS=["http://localhost:8081"]' advisory-prototype
```

In einem zweiten Terminal die Pages-Variante bauen und ausliefern:

```bash
scripts/build-pages.sh /tmp/pages http://localhost:8080
python3 -m http.server 8081 --directory /tmp/pages
```

Dann <http://localhost:8081> öffnen und den Zugangscode `test` eingeben.
