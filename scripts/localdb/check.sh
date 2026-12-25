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

want_versions="$(cd "$APP/supabase/migrations" && ls [0-9]*_*.sql | sed -E 's/_.*//' | sort | tr '\n' ' ')"
have_versions="$(q "select version from supabase_migrations.schema_migrations order by version" | tr '\n' ' ')"
check "migrations applied" "$want_versions" "$have_versions"
check "play solve pack potluck:m87a:srp-btn-bb:v2" 1 "$(q "select count(*) from public.play_solve_packs where id = 'potluck:m87a:srp-btn-bb:v2'")"
profiles="$(q "select count(*) from public.profiles")"
check "at least 2 profiles" yes "$([ "$profiles" -ge 2 ] && echo yes || echo "no ($profiles)")"
lessons="$(q "select count(*) from public.lessons")"
check "lessons seeded" yes "$([ "$lessons" -gt 0 ] && echo yes || echo "no ($lessons)")"
exit "$fail"
