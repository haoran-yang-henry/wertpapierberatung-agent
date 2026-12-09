#!/usr/bin/env bash
# Baut die Oberfläche als statische Seite für GitHub Pages: index.html + static/, dazu config.js mit der URL des
# Agent Service (Cloud Run). Genutzt von .github/workflows/pages.yml und vom E2E-Test e2e/pages_frontend.spec.js.
#
# Aufruf: scripts/build-pages.sh <Zielordner> <URL des Agent Service>
set -euo pipefail
out=${1:?Zielordner fehlt}
api=${2:?URL des Agent Service fehlt}
case "$api" in http://*|https://*) ;; *) echo "URL des Agent Service muss mit http(s):// beginnen: $api" >&2; exit 1 ;; esac
if [ -e "$out" ] && [ -n "$(ls -A "$out")" ] && [ ! -e "$out/.nojekyll" ]; then
  echo "Zielordner ist nicht leer und stammt nicht von diesem Skript: $out" >&2; exit 1
fi
src="$(cd "$(dirname "$0")/.." && pwd)/agent/src/advisory_agent/static"
rm -rf "$out" && mkdir -p "$out/static"
cp "$src/index.html" "$out/"
cp -R "$src/." "$out/static/"
rm "$out/static/index.html"
python3 - "$api" > "$out/static/config.js" <<'PY'
import json, sys
print("/* Erzeugt von scripts/build-pages.sh: Oberfläche auf GitHub Pages, Agent Service unter dieser URL */")
print("window.ADVISORY_CONFIG = { apiBase: %s };" % json.dumps(sys.argv[1].rstrip("/")))
PY
touch "$out/.nojekyll"  # Dateien unverändert ausliefern (kein Jekyll)
echo "Seite gebaut: $out (Agent Service: $api)"
