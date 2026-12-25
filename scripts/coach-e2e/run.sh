#!/usr/bin/env bash
# The coach end-to-end run (#62): the real engine, dev:local and a real
# browser, engine up and down. See scripts/coach-e2e/README.md.
#
#   bash scripts/coach-e2e/run.sh
#
# This wrapper only CHECKS, writes a fresh engine key, and hands over to
# e2e.mjs. It refuses (exit 2) before anything starts when:
#   - the production guard fails (scripts/localdb/guard.sh: the shell, the
#     .env.localdev values and parity, a linked supabase/);
#   - ENGINE_URL or ENGINE_API_KEY is exported (the run sets its own) or is
#     defined in .env.localdev (dev.sh would let that value win);
#   - the engine binary or the model directory is missing;
#   - port 3100, the API port (8011) or 8090 is in use;
#   - the local stack is not running, or migration 0017 (coach_explanations)
#     is not applied to it.
# The key is written to scripts/coach-e2e/.local/engine.key (mode 600) and
# passed to e2e.mjs as a FILE PATH: it is never printed and never in an argv.
#
# Test hooks (run.test.sh): COACH_E2E_PORTS (ports to check), plus the
# guard's POTLUCK_APP_ROOT / POTLUCK_PROD_ENV_FILE.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
. "$HERE/../localdb/guard.sh"

for name in ENGINE_URL ENGINE_API_KEY; do
  if eval "[ -n \"\${$name+x}\" ]"; then
    _localdb_die "$name is exported in your shell. The E2E starts its own engine on 127.0.0.1:8090 with a fresh key; unset $name and rerun."
  fi
done
localdb_guard_preflight
localdb_guard_localdev
localdb_guard_no_engine_in_localdev

APP="$(localdb_app_root)"
cd "$APP"

ENGINE_DIR="${COACH_E2E_ENGINE_DIR:-$HOME/code/inference-engine}"
MODEL="models/smollm2-1.7b-instruct-q8"
[ -x "$ENGINE_DIR/build/engine" ] || \
  _localdb_die "the engine binary (build/engine in the inference-engine checkout) is missing. Build it in that repo first; this script never builds it. Override the checkout with COACH_E2E_ENGINE_DIR."
[ -d "$ENGINE_DIR/$MODEL" ] || _localdb_die "the model directory $MODEL is missing from the inference-engine checkout."

API_PORT="$(_localdb_env_value "$APP/.env.localdev" API_PORT)"
PORTS="${COACH_E2E_PORTS:-3100 ${API_PORT:-8011} 8090}"
for port in $PORTS; do
  if (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null; then
    _localdb_die "port $port is already in use. Stop the other dev:local, API or engine (and wait for any coach eval to finish) first."
  fi
done

probe="$(docker exec supabase_db_potluck-local psql -U postgres -tAc \
  "select to_regclass('public.coach_explanations') is not null" 2>/dev/null)" || \
  _localdb_die "the local Supabase stack is not running. Start it with: npm run localdb:up"
case "$probe" in
  *t*) ;;
  *) _localdb_die "coach_explanations is missing from the local DB. Apply migration 0017: bash scripts/localdb/apply-migration.sh supabase/migrations/0017_m12a_coach_explanations.sql" ;;
esac

LOCAL_DIR="$APP/scripts/coach-e2e/.local"
mkdir -p "$LOCAL_DIR"
chmod 700 "$LOCAL_DIR"
KEY_FILE="$LOCAL_DIR/engine.key"
rm -f "$KEY_FILE"
(umask 077 && openssl rand -hex 16 > "$KEY_FILE")

load="$(uptime | sed -n 's/.*load averages*: *\([0-9.]*\).*/\1/p')"
case "$load" in
  [3-9].*|[1-9][0-9]*) printf 'coach-e2e: warning: 1-minute load average is %s; live notes have a 3 s budget, so a busy machine makes them flaky.\n' "$load" >&2 ;;
esac

export COACH_E2E_KEY_FILE="$KEY_FILE" COACH_E2E_ENGINE_DIR="$ENGINE_DIR" COACH_E2E_MODEL="$MODEL"
exec node "$APP/scripts/coach-e2e/e2e.mjs"
