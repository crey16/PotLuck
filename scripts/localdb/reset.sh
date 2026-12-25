#!/usr/bin/env bash
# Wipe the LOCAL database back to migrations + seed.sql and recreate the test
# users with NEW passwords (the only place passwords rotate). Every worktree
# sees the new ones through its .env.localdev.users symlink.
#
#   bash scripts/localdb/reset.sh
set -euo pipefail
. "$(cd "$(dirname "$0")" && pwd)/guard.sh"
localdb_guard_preflight
. "$LOCALDB_DIR/state.sh"

cd "$(localdb_app_root)"

localdb_reset() {
  localdb_sync_signing_key
  # Local by default; never pass --remote here.
  supabase db reset
  bash "$LOCALDB_DIR/env.sh"
  LOCALDB_ROTATE=1 bash "$LOCALDB_DIR/users.sh"
  bash "$LOCALDB_DIR/check.sh"
}
localdb_with_lock localdb_reset
