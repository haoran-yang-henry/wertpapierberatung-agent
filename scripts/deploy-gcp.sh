#!/usr/bin/env bash
# Deployt den Prototyp als einen Cloud-Run-Dienst: Advisory Core, MCP-Server und Agent Service in einem Container,
# Daten im Speicher, höchstens eine Instanz (docs/deployment.md).
#
# Voraussetzungen: gcloud (angemeldet), Docker, .env mit ANTHROPIC_API_KEY.
# Idempotent: legt Artifact-Registry-Repository, Dienstkonto und Secrets nur an, wenn sie fehlen.
#
# Projekt: PROJECT, sonst GCP_PROJECT aus .env, sonst das Standardprojekt von gcloud.
# Optional: REGION (europe-west1), SERVICE (advisory-prototype), REPOSITORY (advisory),
#           PAGES_ORIGIN (Standard: https://<owner>.github.io aus dem Git-Remote),
#           TRACING_ENVIRONMENT (Langfuse-Umgebung, Standard cloudrun)
# Langfuse-Tracing: an, wenn LANGFUSE_PUBLIC_KEY und LANGFUSE_SECRET_KEY in .env stehen; der Secret Key geht in
# Secret Manager, Public Key und LANGFUSE_BASE_URL als Umgebungsvariablen.
set -euo pipefail
cd "$(dirname "$0")/.."

# Wert aus .env nur in eine Pipe oder Variable schreiben, nie ins Terminal
env_value() {
  [ -f .env ] || return 0
  python3 - "$1" <<'PY'
import sys
from pathlib import Path
for line in Path(".env").read_text(encoding="utf-8").splitlines():
    key, sep, value = line.partition("=")
    if sep and key.strip() == sys.argv[1]:
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        sys.stdout.write(value)
        break
PY
}

PROJECT=${PROJECT:-$(env_value GCP_PROJECT)}
PROJECT=${PROJECT:-$(gcloud config get-value project 2>/dev/null)}
REGION=${REGION:-europe-west1}
SERVICE=${SERVICE:-advisory-prototype}
REPOSITORY=${REPOSITORY:-advisory}
[ -n "$PROJECT" ] || { echo "Kein GCP-Projekt: PROJECT=<id>, GCP_PROJECT in .env oder gcloud config set project <id>" >&2; exit 1; }
owner=$(git remote get-url origin | sed -E 's#^(https://github\.com/|git@github\.com:)([^/]+)/.*#\2#' | tr '[:upper:]' '[:lower:]')
PAGES_ORIGIN=${PAGES_ORIGIN:-https://${owner}.github.io}
SA_NAME="${SERVICE}-run"
SA="${SA_NAME}@${PROJECT}.iam.gserviceaccount.com"
KEY_SECRET="${SERVICE}-anthropic-api-key"
CODE_SECRET="${SERVICE}-access-code"
LANGFUSE_SECRET="${SERVICE}-langfuse-secret-key"
TRACING_ENVIRONMENT=${TRACING_ENVIRONMENT:-cloudrun}
langfuse=""
if [ -n "$(env_value LANGFUSE_PUBLIC_KEY | head -c 1)" ] &&
  [ -n "$(env_value LANGFUSE_SECRET_KEY | head -c 1)" ]; then
  langfuse=1
fi
IMAGE="${REGION}-docker.pkg.dev/${PROJECT}/${REPOSITORY}/${SERVICE}:$(git rev-parse --short HEAD)-$(date -u +%Y%m%d%H%M%S)"
run() { gcloud --project "$PROJECT" "$@"; }
# In einem neuen Projekt greifen frisch aktivierte APIs und neue Dienstkonten oft erst nach ein, zwei Minuten
retry() {
  local attempts=$1 i
  shift
  for ((i = 1; i <= attempts; i++)); do
    "$@" && return 0
    if [ "$i" -lt "$attempts" ]; then echo "… neuer Versuch in $((i * 10)) s" >&2; sleep $((i * 10)); fi
  done
  return 1
}

echo "Projekt $PROJECT · Region $REGION · Dienst $SERVICE · Oberfläche $PAGES_ORIGIN"
run services enable run.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com iam.googleapis.com

run artifacts repositories describe "$REPOSITORY" --location "$REGION" >/dev/null 2>&1 ||
  retry 6 run artifacts repositories create "$REPOSITORY" --repository-format docker --location "$REGION" \
    --description "KI-Wertpapierberatung (Prototyp)"
run iam service-accounts describe "$SA" >/dev/null 2>&1 ||
  retry 6 run iam service-accounts create "$SA_NAME" --display-name "KI-Wertpapierberatung (Cloud Run)"

secret_exists() { run secrets describe "$1" >/dev/null 2>&1; }
create_key_secret() {
  secret_exists "$KEY_SECRET" ||
    env_value ANTHROPIC_API_KEY | run secrets create "$KEY_SECRET" --replication-policy automatic --data-file=-
}
create_code_secret() {
  secret_exists "$CODE_SECRET" ||
    printf '%s' "$new_code" | run secrets create "$CODE_SECRET" --replication-policy automatic --data-file=-
}
if ! secret_exists "$KEY_SECRET"; then
  [ -n "$(env_value ANTHROPIC_API_KEY | head -c 1)" ] || { echo "ANTHROPIC_API_KEY fehlt in .env" >&2; exit 1; }
  retry 6 create_key_secret
fi
new_code=""
if ! secret_exists "$CODE_SECRET"; then
  new_code=$(python3 -c 'import secrets; print(secrets.token_urlsafe(9))')
  retry 6 create_code_secret
fi
create_langfuse_secret() {
  secret_exists "$LANGFUSE_SECRET" ||
    env_value LANGFUSE_SECRET_KEY | run secrets create "$LANGFUSE_SECRET" --replication-policy automatic --data-file=-
}
secrets=("$KEY_SECRET" "$CODE_SECRET")
secret_vars="ANTHROPIC_API_KEY=${KEY_SECRET}:latest,ACCESS_CODE=${CODE_SECRET}:latest"
if [ -n "$langfuse" ]; then
  secret_exists "$LANGFUSE_SECRET" || retry 6 create_langfuse_secret
  secrets+=("$LANGFUSE_SECRET")
  secret_vars+=",LANGFUSE_SECRET_KEY=${LANGFUSE_SECRET}:latest"
fi
for secret in "${secrets[@]}"; do
  retry 6 run secrets add-iam-policy-binding "$secret" --member "serviceAccount:$SA" \
    --role roles/secretmanager.secretAccessor --condition None >/dev/null
done

gcloud auth configure-docker "${REGION}-docker.pkg.dev" --quiet
docker build --platform linux/amd64 -t "$IMAGE" .
retry 3 docker push "$IMAGE"

envfile=$(mktemp)
trap 'rm -f "$envfile"' EXIT
lf_public="" lf_base=""
if [ -n "$langfuse" ]; then
  lf_public=$(env_value LANGFUSE_PUBLIC_KEY)
  lf_base=$(env_value LANGFUSE_BASE_URL)
fi
LF_PUBLIC_KEY="$lf_public" LF_BASE_URL="${lf_base:-https://cloud.langfuse.com}" LF_ENVIRONMENT="$TRACING_ENVIRONMENT" \
  python3 - "$PAGES_ORIGIN" > "$envfile" <<'PY'
import json, os, sys
env = {"CORS_ORIGINS": json.dumps([sys.argv[1]]), "LLM_OFFLINE": "false"}
if os.environ["LF_PUBLIC_KEY"]:
    env |= {"LANGFUSE_PUBLIC_KEY": os.environ["LF_PUBLIC_KEY"], "LANGFUSE_BASE_URL": os.environ["LF_BASE_URL"],
            "LANGFUSE_TRACING_ENVIRONMENT": os.environ["LF_ENVIRONMENT"]}
for key, value in env.items():
    print(f"{key}: {json.dumps(value)}")
PY

# Eine Instanz: Daten liegen im Speicher. CPU immer zugeteilt: Läufe arbeiten nach einem Verbindungsabbruch weiter.
retry 3 run run deploy "$SERVICE" --region "$REGION" --image "$IMAGE" --service-account "$SA" --allow-unauthenticated \
  --port 8080 --cpu 1 --memory 1Gi --concurrency 80 --timeout 3600 \
  --min-instances 0 --max-instances 1 --no-cpu-throttling --cpu-boost \
  --env-vars-file "$envfile" \
  --set-secrets "$secret_vars"

url=$(run run services describe "$SERVICE" --region "$REGION" --format 'value(status.url)')
echo
echo "Agent Service und Oberfläche: $url"
if [ -n "$new_code" ]; then
  echo "Zugangscode (neu, in Secret Manager: $CODE_SECRET): $new_code"
else
  echo "Zugangscode: gcloud secrets versions access latest --secret $CODE_SECRET --project $PROJECT"
fi
if [ -n "$langfuse" ]; then
  echo "Langfuse-Tracing: an (Umgebung $TRACING_ENVIRONMENT)"
else
  echo "Langfuse-Tracing: aus (LANGFUSE_PUBLIC_KEY und LANGFUSE_SECRET_KEY in .env setzen)"
fi
echo "GitHub Pages: gh variable set AGENT_API_URL --body \"$url\"   (docs/deployment.md)"
