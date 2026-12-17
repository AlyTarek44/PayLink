#!/usr/bin/env bash
# Measure the memory of the running stack, for the lean vs broker comparison in docs/adr.
#
#   docker compose up -d --wait                          # lean: api + db + mock-billers
#   scripts/measure_memory.sh lean
#   docker compose --profile broker up -d --wait         # adds redis and the two workers
#   EVENT_BUS=redis docker compose --profile broker up -d --wait
#   scripts/measure_memory.sh broker
#
# Appends one table to docs/memory-measurements.md (commit it as evidence).
set -euo pipefail
cd "$(dirname "$0")/.."

LABEL="${1:?usage: scripts/measure_memory.sh <label>}"
OUT="docs/memory-measurements.md"
sleep 20  # let the containers settle after start-up

{
  echo
  echo "### ${LABEL} - $(date -u +%Y-%m-%dT%H:%MZ)"
  echo
  echo "| Container | Memory used |"
  echo "|---|---|"
  docker stats --no-stream --format '{{.Name}}|{{.MemUsage}}' |
    awk -F'|' '{split($2, m, " / "); printf "| %s | %s |\n", $1, m[1]}'
} | tee -a "$OUT"
