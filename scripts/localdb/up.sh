#!/usr/bin/env bash
# Start the LOCAL Supabase stack and make this checkout ready for `npm run dev:local`.
#
#   bash scripts/localdb/up.sh      (npm run localdb:up)
#
# Safe to rerun, and safe to run from several worktrees at once: they take
# turns on a machine-wide lock, share one signing key and one users file
# (~/.potluck-localdb, see state.sh), and reuse a stack that is already
# running. Nothing is rotated here; only reset.sh issues new passwords.
#
# Steps: guard -> Docker check -> shared signing key -> supabase start (only if
# not running; applies supabase/migrations + seed.sql on a fresh volume) ->
# .env.localdev -> test users -> post-checks.
set -euo pipefail
. "$(cd "$(dirname "$0")" && pwd)/guard.sh"
localdb_guard_preflight
. "$LOCALDB_DIR/state.sh"

APP="$(localdb_app_root)"
cd "$APP"

command -v supabase >/dev/null 2>&1 || _localdb_die "Supabase CLI not found. Install it: brew install supabase/tap/supabase"
docker info >/dev/null 2>&1 || _localdb_die "Docker is not running. Start Docker Desktop and rerun."

localdb_up() {
  localdb_sync_signing_key
  if supabase status >/dev/null 2>&1; then
    echo "localdb: stack potluck-local is already running; reusing it"
  else
    # Drop the status line the CLI prints at the end: it carries the local keys.
    supabase start 2>&1 | grep -vE '(KEY|SECRET)' || true
    supabase status >/dev/null 2>&1 || _localdb_die "supabase start failed (rerun 'supabase start' to see the full output)"
  fi
  bash "$LOCALDB_DIR/env.sh"
  bash "$LOCALDB_DIR/users.sh"
  echo "localdb: post-checks"
  bash "$LOCALDB_DIR/check.sh"
}
localdb_with_lock localdb_up

echo
echo "localdb: ready. Studio http://127.0.0.1:54323 · Mail http://127.0.0.1:54324"
echo "localdb: next: npm run dev:local, then sign in at http://localhost:3100/login"
echo "localdb: test users: .env.localdev.users (-> $(localdb_state_dir)/users.env)"
