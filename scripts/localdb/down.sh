#!/usr/bin/env bash
# Stop the local Supabase stack. Data is kept unless you pass --purge.
#
#   bash scripts/localdb/down.sh            stop, keep the local database
#   bash scripts/localdb/down.sh --purge    stop and delete the local data volumes
set -euo pipefail
. "$(cd "$(dirname "$0")" && pwd)/guard.sh"
localdb_guard_preflight

cd "$(localdb_app_root)"
# --project-id: stop works even before supabase/signing_keys.json exists.
if [ "${1:-}" = "--purge" ]; then
  supabase stop --project-id potluck-local --no-backup
else
  supabase stop --project-id potluck-local
fi
