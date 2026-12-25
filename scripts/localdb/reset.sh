#!/usr/bin/env bash
# Wipe the LOCAL database back to migrations + seed.sql, then recreate the test users.
#
#   bash scripts/localdb/reset.sh
set -euo pipefail
. "$(cd "$(dirname "$0")" && pwd)/guard.sh"
localdb_guard_preflight

cd "$(localdb_app_root)"
# Local by default; never pass --remote here.
supabase db reset
bash "$LOCALDB_DIR/env.sh"
bash "$LOCALDB_DIR/users.sh"
bash "$LOCALDB_DIR/check.sh"
