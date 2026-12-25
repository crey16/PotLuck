#!/usr/bin/env bash
# Ensure the two local test users exist through the LOCAL GoTrue admin API.
# Passwords live in the shared ~/.potluck-localdb/users.env (see state.sh);
# this checkout's .env.localdev.users is a symlink to it. Reruns never change
# a password; reset.sh sets LOCALDB_ROTATE=1 to issue new ones.
set -euo pipefail
. "$(cd "$(dirname "$0")" && pwd)/guard.sh"
localdb_guard_preflight
localdb_guard_localdev
. "$LOCALDB_DIR/state.sh"

APP="$(localdb_app_root)"
cd "$APP"
LOCALDB_SUPABASE_URL="$(_localdb_env_value "$APP/.env.localdev" SUPABASE_URL)"
localdb_guard_target "SUPABASE_URL in .env.localdev" "$LOCALDB_SUPABASE_URL"
LOCALDB_SERVICE_ROLE_KEY="$(_localdb_env_value "$APP/.env.localdev" SUPABASE_SERVICE_ROLE_KEY)"
localdb_link_users
export LOCALDB_SUPABASE_URL LOCALDB_SERVICE_ROLE_KEY
export LOCALDB_USERS_FILE="$(localdb_state_dir)/users.env"
export LOCALDB_ROTATE="${LOCALDB_ROTATE:-}"
node "$LOCALDB_DIR/users.mjs"
