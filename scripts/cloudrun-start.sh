#!/usr/bin/env bash
# Startbefehl des Containers (Dockerfile, Cloud Run): Advisory Core (:8000) und MCP-Server (:8200) nur auf localhost,
# danach der Agent Service auf $PORT. Endet einer der Prozesse, stoppt der Container; Cloud Run startet ihn neu, die
# Daten (im Speicher) beginnen dann wieder beim Demo-Stand.
set -uo pipefail

pids=()
trap 'kill -TERM "${pids[@]}" 2>/dev/null; wait; exit 0' TERM INT

uvicorn advisory.main:app --host 127.0.0.1 --port 8000 --no-access-log & pids+=($!)
uvicorn advisory_mcp.main:app --host 127.0.0.1 --port 8200 --no-access-log & pids+=($!)
# uvicorn öffnet den Port erst nach dem Start der Anwendung: offener Port = bereit
for port in 8000 8200; do
  for _ in $(seq 1 120); do (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null && break; sleep 0.25; done
done
uvicorn advisory_agent.main:app --host 0.0.0.0 --port "${PORT:-8080}" --proxy-headers --forwarded-allow-ips '*' \
  & pids+=($!)

wait -n
echo "Ein Dienst ist beendet (Status $?) – Container stoppt" >&2
kill -TERM "${pids[@]}" 2>/dev/null
wait
exit 1
