#!/usr/bin/env bash
# Deploy the full PayLink stack with Docker Compose on this machine.
#
#   scripts/deploy.sh [tag]      tag defaults to the current git commit (short SHA)
#
# Steps: build images with the new tag, start the stack, wait for the health checks, then
# call /health. If anything fails the previous tag is started again (scripts/rollback.sh).
# Run by the "deploy" job of .github/workflows/ci.yml on the team laptop (self-hosted runner).
set -euo pipefail
cd "$(dirname "$0")/.."

TAG="${1:-$(git rev-parse --short HEAD)}"
STATE_DIR=".deploy"
HEALTH_URL="${HEALTH_URL:-http://localhost:8000/health}"
mkdir -p "$STATE_DIR"

[ -f .env ] || cp .env.example .env

CURRENT=""
[ -f "$STATE_DIR/current_tag" ] && CURRENT="$(cat "$STATE_DIR/current_tag")"

echo "==> Deploying tag $TAG (currently running: ${CURRENT:-nothing})"
export PAYLINK_TAG="$TAG"

if docker compose up -d --build --wait --wait-timeout 120 \
  && curl --fail --silent --show-error --retry 15 --retry-delay 2 --retry-all-errors "$HEALTH_URL"; then
  echo
  [ -n "$CURRENT" ] && echo "$CURRENT" > "$STATE_DIR/previous_tag"
  echo "$TAG" > "$STATE_DIR/current_tag"
  echo "==> Deploy of $TAG succeeded"
  exit 0
fi

echo
echo "==> Deploy of $TAG FAILED" >&2
docker compose logs --tail 50 api >&2 || true
if [ -n "$CURRENT" ]; then
  echo "==> Rolling back to $CURRENT" >&2
  PREVIOUS_OVERRIDE="$CURRENT" "$(dirname "$0")/rollback.sh"
fi
exit 1
