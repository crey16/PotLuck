#!/usr/bin/env bash
# Run the FastAPI API for the coach eval (#61) against the LOCAL stack.
#
#   ENGINE_URL=http://127.0.0.1:8090 ENGINE_API_KEY_FILE=scripts/coach-eval/.local/engine.key \
#     bash scripts/coach-eval/serve-api.sh [run-name]
#
# - Sources scripts/localdb/guard.sh: refuses production targets in the shell
#   and in .env.localdev, and refuses if .env.localdev is missing.
# - ENGINE_URL must be loopback. ENGINE_API_KEY (or a file named by
#   ENGINE_API_KEY_FILE) must be non-empty; it is never echoed.
# - Refuses if the port (8011, or COACH_EVAL_API_PORT) is already in use.
# - uvicorn binds 127.0.0.1 with NO --reload (a reload mid-run would drop the
#   prefix cache and skew latency). Stderr, where the coach's JSON log lines
#   go, is appended to scripts/coach-eval/.local/api-<run-name>.log.
set -euo pipefail
. "$(cd "$(dirname "$0")/../localdb" && pwd)/guard.sh"
localdb_guard_preflight
localdb_guard_localdev

APP="$(localdb_app_root)"
COMMON="$(localdb_common_root)"
cd "$APP"

# The caller's engine settings win over anything in .env.localdev.
CALLER_ENGINE_URL="${ENGINE_URL:-}"
CALLER_KEY="${ENGINE_API_KEY:-}"
CALLER_KEY_FILE="${ENGINE_API_KEY_FILE:-}"
set -a
. ./.env.localdev
set +a
localdb_guard_environment
ENGINE_URL="${CALLER_ENGINE_URL:-${ENGINE_URL:-}}"
[ -n "$ENGINE_URL" ] || _localdb_die "ENGINE_URL is not set (the engine runs on http://127.0.0.1:8090)"
localdb_guard_target "ENGINE_URL" "$ENGINE_URL"

ENGINE_API_KEY="${CALLER_KEY:-${ENGINE_API_KEY:-}}"
if [ -z "$ENGINE_API_KEY" ] && [ -n "$CALLER_KEY_FILE" ]; then
  [ -r "$CALLER_KEY_FILE" ] || _localdb_die "ENGINE_API_KEY_FILE is not readable"
  ENGINE_API_KEY="$(tr -d '[:space:]' < "$CALLER_KEY_FILE")"
fi
[ -n "$ENGINE_API_KEY" ] || _localdb_die "ENGINE_API_KEY is empty (set it, or ENGINE_API_KEY_FILE)"
export ENGINE_URL ENGINE_API_KEY

PORT="${COACH_EVAL_API_PORT:-8011}"
if (exec 3<>"/dev/tcp/127.0.0.1/$PORT") 2>/dev/null; then
  _localdb_die "port $PORT is already in use - stop the other API (npm run dev:local?) first"
fi

RUN="${1:-$(date +%Y%m%d-%H%M%S)}"
case "$RUN" in *[!A-Za-z0-9_-]*) _localdb_die "run name may use only letters, digits, - and _" ;; esac
LOCAL_DIR="$APP/scripts/coach-eval/.local"
mkdir -p "$LOCAL_DIR"
chmod 700 "$LOCAL_DIR"
LOG="$LOCAL_DIR/api-$RUN.log"

UVICORN=uvicorn
for candidate in "$APP/.venv/bin/uvicorn" "$COMMON/.venv/bin/uvicorn"; do
  if [ -x "$candidate" ]; then UVICORN="$candidate"; break; fi
done

printf 'coach-eval API on http://127.0.0.1:%s (no reload); coach log: scripts/coach-eval/.local/api-%s.log\n' "$PORT" "$RUN"
exec "$UVICORN" api.index:app --host 127.0.0.1 --port "$PORT" 2>>"$LOG"
