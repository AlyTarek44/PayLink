#!/usr/bin/env bash
# Return the stack to the previously deployed version.
#
#   scripts/rollback.sh          uses .deploy/previous_tag
#
# Images for earlier tags are still on this machine, so nothing is rebuilt. The database is
# not touched: migrations are written to be backward compatible for one release (add
# columns and tables, never drop in the same release).
set -euo pipefail
cd "$(dirname "$0")/.."

STATE_DIR=".deploy"
HEALTH_URL="${HEALTH_URL:-http://localhost:8000/health}"

TARGET="${PREVIOUS_OVERRIDE:-}"
if [ -z "$TARGET" ] && [ -f "$STATE_DIR/previous_tag" ]; then
  TARGET="$(cat "$STATE_DIR/previous_tag")"
fi
if [ -z "$TARGET" ]; then
  echo "No previous version recorded in $STATE_DIR; nothing to roll back to." >&2
  exit 1
fi

echo "==> Rolling back to $TARGET"
export PAYLINK_TAG="$TARGET"
docker compose up -d --no-build --wait --wait-timeout 120
curl --fail --silent --show-error --retry 15 --retry-delay 2 --retry-all-errors "$HEALTH_URL"
echo
echo "$TARGET" > "$STATE_DIR/current_tag"
echo "==> Rollback to $TARGET complete"
