#!/usr/bin/env bash
# Create (or refresh) the two local test users through the LOCAL GoTrue admin API.
# Credentials go to .env.localdev.users (git-ignored, mode 600).
set -euo pipefail
. "$(cd "$(dirname "$0")" && pwd)/guard.sh"
localdb_guard_preflight
localdb_guard_localdev

APP="$(localdb_app_root)"
LOCALDB_SUPABASE_URL="$(_localdb_env_value "$APP/.env.localdev" SUPABASE_URL)"
localdb_guard_target "SUPABASE_URL in .env.localdev" "$LOCALDB_SUPABASE_URL"
LOCALDB_SERVICE_ROLE_KEY="$(_localdb_env_value "$APP/.env.localdev" SUPABASE_SERVICE_ROLE_KEY)"
export LOCALDB_SUPABASE_URL LOCALDB_SERVICE_ROLE_KEY
export LOCALDB_USERS_FILE="$APP/.env.localdev.users"
node "$LOCALDB_DIR/users.mjs"
