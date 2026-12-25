#!/usr/bin/env bash
# Run Next (port 3100) + the FastAPI API (port 8011) against the LOCAL stack.
#
#   bash scripts/localdb/dev.sh      (npm run dev:local)
#
# Every .env.localdev key is EXPORTED before Next and uvicorn start. Neither
# overwrites a variable that is already exported, so .env.local's production
# values never apply - provided .env.localdev defines every name .env.local
# does, which the guard checks before anything runs.
#
# The coach (#62): ENGINE_URL / ENGINE_API_KEY are EXPORTED for a run, never
# put in .env.localdev (refused below), e.g.
#   ENGINE_URL=http://127.0.0.1:8090 ENGINE_API_KEY="$(cat <keyfile>)" npm run dev:local
set -euo pipefail
. "$(cd "$(dirname "$0")" && pwd)/guard.sh"
localdb_guard_preflight
localdb_guard_localdev
localdb_guard_no_engine_in_localdev

APP="$(localdb_app_root)"
COMMON="$(localdb_common_root)"
cd "$APP"

set -a
. ./.env.localdev
set +a
localdb_guard_environment
API_PORT="${API_PORT:-8011}"

UVICORN=uvicorn
for candidate in "$APP/.venv/bin/uvicorn" "$COMMON/.venv/bin/uvicorn"; do
  if [ -x "$candidate" ]; then UVICORN="$candidate"; break; fi
done

# Next inlines NEXT_PUBLIC_* at compile time. Always start from an empty build
# cache so nothing compiled against .env.local (production) can be served.
rm -rf .next

node scripts/sync-solve-pack.mjs
exec npx concurrently -n next,api -c blue,green \
  "next dev -p 3100" \
  "$UVICORN api.index:app --port $API_PORT --reload --env-file .env.localdev"
