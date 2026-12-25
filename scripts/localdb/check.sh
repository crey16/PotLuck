#!/usr/bin/env bash
# Post-start checks against the LOCAL database container. Exits non-zero on any mismatch.
set -euo pipefail
. "$(cd "$(dirname "$0")" && pwd)/guard.sh"
localdb_guard_preflight

APP="$(localdb_app_root)"
DB_CONTAINER="supabase_db_potluck-local"
q() { docker exec "$DB_CONTAINER" psql -U postgres -d postgres -tAc "$1"; }

fail=0
check() { # label expected actual
  if [ "$2" = "$3" ]; then echo "  ok   $1 ($3)"; else echo "  FAIL $1: expected $2, got $3"; fail=1; fi
}

# The stack is shared by worktrees with different migration sets, so only a
# migration file in THIS checkout that the ledger lacks is a failure. Versions
# the ledger has but this checkout doesn't (another branch's) are a note.
want_versions="$(cd "$APP/supabase/migrations" && ls [0-9]*_*.sql | sed -E 's/_.*//' | sort)"
have_versions="$(q "select version from supabase_migrations.schema_migrations order by version" | sort)"
missing="$(comm -23 <(printf '%s\n' "$want_versions") <(printf '%s\n' "$have_versions") | tr '\n' ' ' | sed 's/ *$//')"
extra="$(comm -13 <(printf '%s\n' "$want_versions") <(printf '%s\n' "$have_versions") | { grep . || true; } | tr '\n' ' ' | sed 's/ *$//')"
if [ -z "$missing" ]; then
  echo "  ok   migrations applied (all $(printf "%s\n" "$want_versions" | grep -c . || true) in this checkout are in the ledger)"
else
  echo "  FAIL migrations applied: missing from the ledger: $missing"
  echo "       apply each with: bash scripts/localdb/apply-migration.sh supabase/migrations/<file> (or npm run localdb:reset)"
  fail=1
fi
if [ -n "$extra" ]; then
  echo "  note ledger also has versions not in this checkout (another worktree's): $extra"
fi
check "play solve pack potluck:m87a:srp-btn-bb:v2" 1 "$(q "select count(*) from public.play_solve_packs where id = 'potluck:m87a:srp-btn-bb:v2'")"
profiles="$(q "select count(*) from public.profiles")"
check "at least 2 profiles" yes "$([ "$profiles" -ge 2 ] && echo yes || echo "no ($profiles)")"
lessons="$(q "select count(*) from public.lessons")"
check "lessons seeded" yes "$([ "$lessons" -gt 0 ] && echo yes || echo "no ($lessons)")"
exit "$fail"
