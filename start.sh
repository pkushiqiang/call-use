#!/usr/bin/env bash
# Start the call-use voice worker and the REST API + operator console together.
#
#   ./start.sh                 worker + API/console on http://127.0.0.1:8000/console/
#   ./start.sh --console-only  API/console only (worker runs elsewhere)
#   ./start.sh --worker-only   worker only
#
# Settings come from .env in this directory (see .env.example). Optional:
#   CALL_USE_HOST  bind address (default 127.0.0.1 -- keep it on loopback; use an
#                  SSH tunnel to reach it from another machine)
#   CALL_USE_PORT  port (default 8000)
#
# Ctrl-C stops both processes. If either one exits, the other is stopped too.
# Written for macOS's bash 3.2 (no `wait -n`).

set -euo pipefail
cd "$(dirname "$0")"

RUN_WORKER=1
RUN_API=1
case "${1:-}" in
  "") ;;
  --console-only) RUN_WORKER=0 ;;
  --worker-only) RUN_API=0 ;;
  -h|--help) sed -n '2,14p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
  *) echo "Unknown option: $1 (try --help)" >&2; exit 2 ;;
esac

BIN=.venv/bin
if [ ! -x "$BIN/python" ]; then
  echo "No .venv found. Run 'make setup' first." >&2
  exit 1
fi

ENV_FILE=.env
if [ ! -f "$ENV_FILE" ]; then
  echo "No .env found. Run '$BIN/call-use setup' or copy .env.example to .env and fill it in." >&2
  exit 1
fi

# Read a variable from the real environment first, then .env (without sourcing .env).
env_value() {
  "$BIN/python" -I - "$1" "$ENV_FILE" <<'PY'
import os, sys
from dotenv import dotenv_values
name, path = sys.argv[1], sys.argv[2]
print(os.environ.get(name) or dotenv_values(path).get(name) or "")
PY
}

HOST="${CALL_USE_HOST:-127.0.0.1}"
PORT="${CALL_USE_PORT:-8000}"

if [ "$RUN_API" = 1 ]; then
  if [ -z "$(env_value API_KEY)" ]; then
    echo "API_KEY is not set (in the environment or .env). The console needs it to log in." >&2
    exit 1
  fi
  case "$HOST" in
    127.0.0.1|localhost|::1) ;;
    *)
      echo "WARNING: binding to $HOST:$PORT. Anyone who can reach that address and knows" >&2
      echo "         API_KEY can place real phone calls and read your contacts." >&2
      echo "         Prefer the default 127.0.0.1 plus an SSH tunnel." >&2
      ;;
  esac
fi

if [ "$RUN_WORKER" = 1 ]; then
  # Fail fast on a bad model / reasoning-effort combination before starting anything.
  if ! "$BIN/python" -c '
import sys
from dotenv import load_dotenv
load_dotenv(".env")
from call_use.llm_config import validate_llm_config
errors = validate_llm_config()
for e in errors:
    print(f"configuration error: {e}", file=sys.stderr)
sys.exit(1 if errors else 0)
'; then
    exit 1
  fi
fi

PIDS=()
cleanup() {
  trap - INT TERM EXIT
  for pid in "${PIDS[@]:-}"; do
    [ -n "$pid" ] && kill "$pid" 2>/dev/null || true
  done
  wait 2>/dev/null || true
}
trap cleanup INT TERM EXIT

if [ "$RUN_WORKER" = 1 ]; then
  echo "Starting voice worker (call-use-worker start)…"
  "$BIN/call-use-worker" start &
  PIDS+=($!)
fi

if [ "$RUN_API" = 1 ]; then
  echo "Starting API + console on http://$HOST:$PORT/console/"
  "$BIN/uvicorn" --factory call_use.server:create_app \
    --env-file "$ENV_FILE" --host "$HOST" --port "$PORT" &
  PIDS+=($!)
fi

# Exit as soon as any child exits, taking the others down with it.
while true; do
  for pid in "${PIDS[@]}"; do
    if ! kill -0 "$pid" 2>/dev/null; then
      status=0
      wait "$pid" || status=$?
      echo "Process $pid exited (status $status); stopping the rest." >&2
      exit "$status"
    fi
  done
  sleep 1
done
