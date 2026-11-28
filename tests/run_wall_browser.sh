#!/usr/bin/env bash
# Browser test for the cover wall, including the slow-image / revoke race.
set -euo pipefail

cd "$(dirname "$0")/.."

if [ -z "${LD_LIBRARY_PATH:-}" ] && [ -d /tmp/browserlibs ]; then
  export LD_LIBRARY_PATH=/tmp/browserlibs/usr/lib/x86_64-linux-gnu:/tmp/browserlibs/lib/x86_64-linux-gnu
fi

DATA_DIR="${DATA_DIR:-$(mktemp -d)}"
PORT="${PORT:-8001}"
export DATA_DIR PORT
export SECRET_KEY="${SECRET_KEY:-wall-browser-secret}"

python3 -m gunicorn --bind "127.0.0.1:${PORT}" --workers 2 --threads 4 app:app \
  >/tmp/gsb-wall-gunicorn.log 2>&1 &
GUNICORN_PID=$!
trap 'kill "$GUNICORN_PID" 2>/dev/null || true' EXIT

for _ in $(seq 1 50); do
  if curl -fsS -o /dev/null "http://127.0.0.1:${PORT}/healthz"; then break; fi
  sleep 0.2
done

export BASE_URL="http://127.0.0.1:${PORT}"
# Prefer a workspace-local playwright, then NODE_PATH fallbacks used in CI.
if [ -d node_modules/playwright ]; then
  node tests/wall_browser_check.mjs
else
  NODE_PATH="${NODE_PATH:-}:/tmp/pwtest/node_modules" node tests/wall_browser_check.mjs
fi
