#!/usr/bin/env bash
# Start the LOCAL Supabase stack and make it ready for `npm run dev:local`.
#
#   bash scripts/localdb/up.sh      (npm run localdb:up)
#
# Safe to rerun. Steps: guard -> Docker check -> local signing key ->
# supabase start (applies supabase/migrations + seed.sql on a fresh volume) ->
# .env.localdev -> two test users -> post-checks.
set -euo pipefail
. "$(cd "$(dirname "$0")" && pwd)/guard.sh"
localdb_guard_preflight

APP="$(localdb_app_root)"
cd "$APP"

command -v supabase >/dev/null 2>&1 || _localdb_die "Supabase CLI not found. Install it: brew install supabase/tap/supabase"
docker info >/dev/null 2>&1 || _localdb_die "Docker is not running. Start Docker Desktop and rerun."

if [ ! -s supabase/signing_keys.json ]; then
  echo "localdb: generating a local ES256 signing key (supabase/signing_keys.json, git-ignored)"
  (umask 077; supabase gen signing-key --algorithm ES256 --append >/dev/null)
fi
chmod 600 supabase/signing_keys.json

supabase start
bash "$LOCALDB_DIR/env.sh"
bash "$LOCALDB_DIR/users.sh"
echo "localdb: post-checks"
bash "$LOCALDB_DIR/check.sh"
echo
echo "localdb: ready. Studio http://127.0.0.1:54323 · Mail http://127.0.0.1:54324"
echo "localdb: next: npm run dev:local, then sign in at http://localhost:3100/login"
