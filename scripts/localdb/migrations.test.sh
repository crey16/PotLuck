#!/usr/bin/env bash
# Tests for apply-migration.sh and check.sh's migration-ledger comparison.
#
#   bash scripts/localdb/migrations.test.sh
#
# Like guard.test.sh: a throwaway app root, a FAKE production env file, and
# PATH shims for docker/psql/supabase/curl/node so nothing touches Docker, the
# network or the real env files. The docker shim records its arguments and
# stdin, and answers check.sh's queries from files in the app root.

set -u

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FAKE_PROD="$HERE/fixtures/fake-prod.env"
FAKE_REF="abcdefghijklmnopqrst"
PROD_URL="https://$FAKE_REF.supabase.co"
PROD_POOLER="postgresql://postgres.$FAKE_REF:pw@aws-0-us-east-1.pooler.supabase.com:6543/postgres"

PASS=0
FAIL=0
SCRATCH="$(mktemp -d "${TMPDIR:-/tmp}/localdb-migrations-test.XXXXXX")"
trap 'rm -rf "$SCRATCH"' EXIT

ok()  { PASS=$((PASS + 1)); printf '  ok   %s\n' "$1"; }
bad() { FAIL=$((FAIL + 1)); printf '  FAIL %s\n' "$1"; [ $# -gt 1 ] && printf '       %s\n' "$2"; }
expect_code() { if [ "$3" = "$2" ]; then ok "$1"; else bad "$1" "expected exit $2, got $3: $4"; fi; }
has()   { case "$3" in *"$2"*) ok "$1" ;; *) bad "$1" "missing '$2' in: $3" ;; esac; }
lacks() { case "$3" in *"$2"*) bad "$1" "unexpected '$2' in: $3" ;; *) ok "$1" ;; esac; }

# Fresh app root with migrations dir and shims. Sets APP, SHIMS, MARKER, STDIN_LOG.
new_app() {
  APP="$(mktemp -d "$SCRATCH/app.XXXXXX")"
  mkdir -p "$APP/supabase/migrations" "$APP/.shims"
  SHIMS="$APP/.shims"
  MARKER="$APP/.marker"
  STDIN_LOG="$APP/.stdin"
  local cmd
  for cmd in curl supabase psql node npx; do
    printf '#!/usr/bin/env bash\necho "%s $*" >> "%s"\nexit 0\n' "$cmd" "$MARKER" > "$SHIMS/$cmd"
    chmod +x "$SHIMS/$cmd"
  done
  cat > "$SHIMS/docker" <<EOF
#!/usr/bin/env bash
echo "docker \$*" >> "$MARKER"
case "\$*" in
  *" -i "*) cat >> "$STDIN_LOG" ;;
esac
case "\$*" in
  *schema_migrations*) cat "$APP/.ledger" 2>/dev/null ;;
  *play_solve_packs*) echo 1 ;;
  *profiles*) echo 2 ;;
  *lessons*) echo 5 ;;
esac
exit \${DOCKER_EXIT:-0}
EOF
  chmod +x "$SHIMS/docker"
  cat > "$APP/.env.localdev" <<'EOF'
NEXT_PUBLIC_SUPABASE_URL=http://127.0.0.1:54321
NEXT_PUBLIC_SUPABASE_ANON_KEY=local-anon
SUPABASE_URL=http://127.0.0.1:54321
SUPABASE_SERVICE_ROLE_KEY=local-service
DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:54322/postgres
NEXT_PUBLIC_SITE_URL=http://localhost:3100
API_PORT=8011
EOF
}

run_isolated() {
  env -i PATH="$SHIMS:/usr/bin:/bin:/usr/sbin:/sbin" HOME="$HOME" TMPDIR="${TMPDIR:-/tmp}" \
    POTLUCK_APP_ROOT="$APP" POTLUCK_PROD_ENV_FILE="$FAKE_PROD" "$@"
}

mig() { printf '%s\n' "${2:-select 1;}" > "$APP/supabase/migrations/$1"; }

echo "apply-migration.sh: refuses production before docker runs"
for var in "SUPABASE_URL=$PROD_URL" "DATABASE_URL=$PROD_POOLER"; do
  new_app; mig 0017_x.sql
  out="$(run_isolated "$var" bash "$HERE/apply-migration.sh" "$APP/supabase/migrations/0017_x.sql" 2>&1)"; code=$?
  if [ "$code" != 0 ] && [ ! -e "$MARKER" ]; then ok "exported ${var%%=*} pointing at prod refused, nothing ran"
  else bad "exported ${var%%=*} pointing at prod refused, nothing ran" "exit=$code marker=$(cat "$MARKER" 2>/dev/null)"; fi
  lacks "refusal does not print the ref" "$FAKE_REF" "$out"
done
new_app; mig 0017_x.sql
sed -i.bak "s#^DATABASE_URL=.*#DATABASE_URL=$PROD_POOLER#" "$APP/.env.localdev"
out="$(run_isolated bash "$HERE/apply-migration.sh" "$APP/supabase/migrations/0017_x.sql" 2>&1)"; code=$?
if [ "$code" != 0 ] && [ ! -e "$MARKER" ]; then ok "prod value in .env.localdev refused, nothing ran"
else bad "prod value in .env.localdev refused, nothing ran" "exit=$code"; fi
new_app; mig 0017_x.sql
mkdir -p "$APP/supabase/.temp" && echo someref > "$APP/supabase/.temp/project-ref"
out="$(run_isolated bash "$HERE/apply-migration.sh" "$APP/supabase/migrations/0017_x.sql" 2>&1)"; code=$?
if [ "$code" != 0 ] && [ ! -e "$MARKER" ]; then ok "linked remote project refused, nothing ran"
else bad "linked remote project refused, nothing ran" "exit=$code"; fi

echo "apply-migration.sh: argument validation"
new_app
out="$(run_isolated bash "$HERE/apply-migration.sh" 2>&1)"; code=$?
expect_code "no argument: usage error" 64 "$code" "$out"
out="$(run_isolated bash "$HERE/apply-migration.sh" "$APP/supabase/migrations/0099_missing.sql" 2>&1)"; code=$?
expect_code "missing file refused" 64 "$code" "$out"
printf 'select 1;\n' > "$APP/notamigration.sql"
out="$(run_isolated bash "$HERE/apply-migration.sh" "$APP/notamigration.sql" 2>&1)"; code=$?
expect_code "file not named NNNN_name.sql refused" 64 "$code" "$out"
mkdir -p "$APP/elsewhere" && printf 'select 1;\n' > "$APP/elsewhere/0017_x.sql"
out="$(run_isolated bash "$HERE/apply-migration.sh" "$APP/elsewhere/0017_x.sql" 2>&1)"; code=$?
expect_code "file outside supabase/migrations refused" 64 "$code" "$out"
mig 0018_txn.sql $'create table a (id int);\nCOMMIT;'
out="$(run_isolated bash "$HERE/apply-migration.sh" "$APP/supabase/migrations/0018_txn.sql" 2>&1)"; code=$?
expect_code "file with its own COMMIT refused (would break the single transaction)" 65 "$code" "$out"
if [ ! -e "$MARKER" ]; then ok "invalid arguments never reach docker"; else bad "invalid arguments never reach docker" "$(cat "$MARKER")"; fi

echo "apply-migration.sh: one transaction, migration + ledger row, skip if present"
new_app
mig 0017_m12a_coach_explanations.sql $'create table if not exists t (id int);\ndo $$ begin\n  perform 1;\nend $$;'
out="$(run_isolated bash "$HERE/apply-migration.sh" "$APP/supabase/migrations/0017_m12a_coach_explanations.sql" 2>&1)"; code=$?
expect_code "applies with exit 0" 0 "$code" "$out"
calls="$(cat "$MARKER" 2>/dev/null)"
has "uses the local container" "docker exec -i supabase_db_potluck-local psql" "$calls"
has "psql runs as one transaction (-1)" " -1" "$calls"
has "psql stops on error" "ON_ERROR_STOP=1" "$calls"
if [ "$(grep -c '^docker ' "$MARKER")" = 1 ]; then ok "exactly one psql call (check, apply and ledger together)"; else bad "exactly one psql call" "$calls"; fi
sql="$(cat "$STDIN_LOG" 2>/dev/null)"
has "locks the ledger first" "lock table supabase_migrations.schema_migrations" "$sql"
has "checks whether the version is present" "where version = '0017'" "$sql"
has "skips when present" '\if :localdb_present' "$sql"
has "includes the migration text" "create table if not exists t (id int);" "$sql"
has "inserts the ledger row" "insert into supabase_migrations.schema_migrations (version, name, statements)" "$sql"
has "ledger row has the version and name" "'0017', 'm12a_coach_explanations'" "$sql"
first_mig="$(printf '%s\n' "$sql" | grep -n 'create table if not exists t' | head -1 | cut -d: -f1)"
first_ins="$(printf '%s\n' "$sql" | grep -n 'insert into supabase_migrations' | head -1 | cut -d: -f1)"
if [ -n "$first_mig" ] && [ -n "$first_ins" ] && [ "$first_mig" -lt "$first_ins" ]; then ok "migration runs before the ledger insert"; else bad "migration runs before the ledger insert"; fi

new_app
mig 0017_x.sql
out="$(run_isolated DOCKER_EXIT=3 bash "$HERE/apply-migration.sh" "$APP/supabase/migrations/0017_x.sql" 2>&1)"; code=$?
if [ "$code" != 0 ]; then ok "psql failure propagates as non-zero exit"; else bad "psql failure propagates as non-zero exit"; fi

echo "check.sh: missing ledger rows fail, extra ones are a note"
new_app; mig 0001_a.sql; mig 0002_b.sql
printf '0001\n0002\n' > "$APP/.ledger"
out="$(run_isolated bash "$HERE/check.sh" 2>&1)"; code=$?
expect_code "ledger matches checkout: pass" 0 "$code" "$out"

printf '0001\n' > "$APP/.ledger"
out="$(run_isolated bash "$HERE/check.sh" 2>&1)"; code=$?
expect_code "checkout migration missing from the ledger: fail" 1 "$code" "$out"
has "failure names the missing version" "0002" "$out"
has "failure points at apply-migration.sh" "apply-migration.sh" "$out"

printf '0001\n0002\n0017\n0018\n' > "$APP/.ledger"
out="$(run_isolated bash "$HERE/check.sh" 2>&1)"; code=$?
expect_code "extra ledger versions from another worktree: pass" 0 "$code" "$out"
has "extra versions listed as a note" "note" "$out"
has "note names the extra versions" "0017 0018" "$out"

new_app; mig 0001_a.sql
out="$(run_isolated SUPABASE_URL="$PROD_URL" bash "$HERE/check.sh" 2>&1)"; code=$?
if [ "$code" != 0 ] && [ ! -e "$MARKER" ]; then ok "check.sh refuses prod before docker runs"; else bad "check.sh refuses prod before docker runs" "exit=$code"; fi

echo
echo "$PASS passed, $FAIL failed"
[ "$FAIL" = 0 ]
