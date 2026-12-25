#!/usr/bin/env bash
# Apply ONE migration file to the LOCAL database and record it in Supabase's
# migration ledger (supabase_migrations.schema_migrations), in a single
# transaction. Non-destructive: unlike localdb:reset it keeps all data and
# does not rotate the test-user passwords other worktrees are using.
#
#   bash scripts/localdb/apply-migration.sh supabase/migrations/0017_m12a_coach_explanations.sql
#
# Idempotent: if the file's version is already in the ledger, nothing runs.
# The ledger is locked first, so two worktrees applying the same file at the
# same time cannot both run it. If the migration fails, the ledger row is not
# written either (psql -1 rolls the whole transaction back).
#
# Exit codes: 0 applied or skipped, 2 refused by the production guard,
# 64 bad arguments, 65 the file manages its own transaction, other = psql error.
set -euo pipefail
. "$(cd "$(dirname "$0")" && pwd)/guard.sh"
localdb_guard_preflight

DB_CONTAINER="supabase_db_potluck-local"

usage() { printf 'apply-migration: %s\nusage: bash scripts/localdb/apply-migration.sh supabase/migrations/NNNN_name.sql\n' "$1" >&2; exit 64; }

[ $# -eq 1 ] || usage "expected exactly one migration file"
file="$1"
[ -f "$file" ] || usage "no such file: $file"

base="$(basename "$file")"
[[ "$base" =~ ^([0-9]{4})_([A-Za-z0-9_]+)\.sql$ ]] || usage "file must be named NNNN_name.sql: $base"
version="${BASH_REMATCH[1]}"
name="${BASH_REMATCH[2]}"

want_dir="$(cd "$(localdb_app_root)/supabase/migrations" 2>/dev/null && pwd -P)" || usage "this checkout has no supabase/migrations"
have_dir="$(cd "$(dirname "$file")" && pwd -P)"
[ "$have_dir" = "$want_dir" ] || usage "file must be in this checkout's supabase/migrations: $file"

# The file runs inside our transaction; its own BEGIN/COMMIT would end it early
# and the ledger row could be written for a half-applied migration.
if grep -qiE '^[[:space:]]*(begin|commit|rollback|start[[:space:]]+transaction)[[:space:]]*;' "$file"; then
  printf 'apply-migration: %s contains its own BEGIN/COMMIT/ROLLBACK; apply it by hand instead.\n' "$base" >&2
  exit 65
fi

# Dollar-quote tag for storing the file text in the ledger; must not occur in it.
tag="localdb_$(od -An -N8 -tx1 /dev/urandom | tr -d ' \n')"
if grep -qF "\$$tag\$" "$file"; then printf 'apply-migration: tag collision, rerun\n' >&2; exit 1; fi

{
  printf '%s\n' \
    "lock table supabase_migrations.schema_migrations in share row exclusive mode;" \
    "select exists (select 1 from supabase_migrations.schema_migrations where version = '$version') as localdb_present \\gset" \
    "\\if :localdb_present" \
    "\\echo 'apply-migration: $version already in the ledger; skipped'" \
    "\\else"
  cat "$file"
  printf '\n'
  printf 'insert into supabase_migrations.schema_migrations (version, name, statements)\nvalues (%s, %s, array[$%s$' "'$version'" "'$name'" "$tag"
  cat "$file"
  printf '$%s$]);\n' "$tag"
  printf '%s\n' \
    "\\echo 'apply-migration: $version applied and recorded in the ledger'" \
    "\\endif"
} | docker exec -i "$DB_CONTAINER" psql -U postgres -d postgres -X -q -v ON_ERROR_STOP=1 -1
