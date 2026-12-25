#!/usr/bin/env bash
# Tests for the local-database guard and the scripts that source it.
#
#   bash scripts/localdb/guard.test.sh
#
# Every test runs against a throwaway app root and a FAKE production env file
# (fixtures/fake-prod.env, invented ref "abcdefghijklmnopqrst"). Nothing here
# touches Docker, the network, the real .env.local or the real .env.localdev.
# Commands that would reach the network (curl, docker, supabase, psql, node,
# npx, uvicorn) are replaced by PATH shims that record that they ran.

set -u

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FIXTURES="$HERE/fixtures"
FAKE_PROD="$FIXTURES/fake-prod.env"
FAKE_REF="abcdefghijklmnopqrst"
PROD_URL="https://$FAKE_REF.supabase.co"
PROD_POOLER="postgresql://postgres.$FAKE_REF:pw@aws-0-us-east-1.pooler.supabase.com:6543/postgres"

PASS=0
FAIL=0
SCRATCH="$(mktemp -d "${TMPDIR:-/tmp}/localdb-guard-test.XXXXXX")"
trap 'rm -rf "$SCRATCH"' EXIT

ok()   { PASS=$((PASS + 1)); printf '  ok   %s\n' "$1"; }
bad()  { FAIL=$((FAIL + 1)); printf '  FAIL %s\n' "$1"; [ $# -gt 1 ] && printf '       %s\n' "$2"; }

# A fresh app root with a shim dir. Sets APP, SHIMS, MARKER.
new_app() {
  APP="$(mktemp -d "$SCRATCH/app.XXXXXX")"
  mkdir -p "$APP/supabase"
  SHIMS="$APP/.shims"
  MARKER="$APP/.marker"
  mkdir -p "$SHIMS"
  local cmd
  for cmd in curl docker supabase psql node npx uvicorn; do
    cat > "$SHIMS/$cmd" <<EOF
#!/usr/bin/env bash
echo "$cmd \$*" >> "$MARKER"
exit 0
EOF
    chmod +x "$SHIMS/$cmd"
  done
}

# A .env.localdev that passes every rule against fake-prod.env.
write_good_localdev() {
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

# Run a command with a clean environment: only PATH (shims first), HOME,
# TMPDIR and the guard's test hooks, plus any VAR=value pairs given first.
run_isolated() {
  env -i PATH="$SHIMS:/usr/bin:/bin:/usr/sbin:/sbin" HOME="$HOME" TMPDIR="${TMPDIR:-/tmp}" \
    POTLUCK_APP_ROOT="$APP" POTLUCK_PROD_ENV_FILE="$FAKE_PROD" "$@"
}

# Source the guard in a subshell and call one function.
guard_call() {
  run_isolated bash -c '. "$1"; shift; "$@"' _ "$HERE/guard.sh" "$@"
}

expect_code() { # name expected_code actual_code output
  if [ "$3" = "$2" ]; then ok "$1"; else bad "$1" "expected exit $2, got $3: $4"; fi
}

no_ref_in() { # name output
  case "$2" in
    *"$FAKE_REF"*) bad "$1" "output leaked the production ref" ;;
    *) ok "$1" ;;
  esac
}

echo "guard: target allowlist / denylist"
new_app
for v in "http://127.0.0.1:54321" "http://localhost:54321" "http://[::1]:54321" \
         "postgresql://postgres:postgres@127.0.0.1:54322/postgres" "http://localhost:3100"; do
  out="$(guard_call localdb_guard_target SUPABASE_URL "$v" 2>&1)"; code=$?
  expect_code "(a) loopback passes: $v" 0 "$code" "$out"
done

out="$(guard_call localdb_guard_target SUPABASE_URL "$PROD_URL" 2>&1)"; code=$?
expect_code "(b) production URL refused" 2 "$code" "$out"
no_ref_in "(f) production URL refusal does not print the ref" "$out"

out="$(guard_call localdb_guard_target DATABASE_URL "$PROD_POOLER" 2>&1)"; code=$?
expect_code "(c) production pooler DSN refused" 2 "$code" "$out"
no_ref_in "(f) pooler refusal does not print the ref" "$out"

out="$(guard_call localdb_guard_target DATABASE_URL "postgresql://postgres.$FAKE_REF:pw@127.0.0.1:5432/postgres" 2>&1)"; code=$?
expect_code "(c) loopback DSN carrying the production ref refused" 2 "$code" "$out"
no_ref_in "(f) that refusal does not print the ref" "$out"

for v in "postgresql://u:p@db.example.com:5432/postgres" "https://db.example.com" \
         "http://127.0.0.1.evil.example:54321" "http://localhost@evil.example:54321" \
         "http://localhost.evil.example" "" "not a url"; do
  out="$(guard_call localdb_guard_target SUPABASE_URL "$v" 2>&1)"; code=$?
  expect_code "(d) non-loopback refused: '$v'" 2 "$code" "$out"
done

echo "guard: production markers without an env file"
out="$(env -i PATH="/usr/bin:/bin" POTLUCK_APP_ROOT="$APP" POTLUCK_PROD_ENV_FILE="$APP/missing.env" \
  bash -c '. "$1"; localdb_guard_target SUPABASE_URL http://127.0.0.1:54321' _ "$HERE/guard.sh" 2>&1)"; code=$?
expect_code "missing prod env file: loopback still passes" 0 "$code" "$out"
out="$(env -i PATH="/usr/bin:/bin" POTLUCK_APP_ROOT="$APP" POTLUCK_PROD_ENV_FILE="$APP/missing.env" \
  bash -c '. "$1"; localdb_guard_target SUPABASE_URL "$2"' _ "$HERE/guard.sh" "$PROD_URL" 2>&1)"; code=$?
expect_code "missing prod env file: allowlist alone refuses prod" 2 "$code" "$out"
no_ref_in "(f) allowlist refusal does not print the value" "$out"

echo "guard: key parity"
new_app
write_good_localdev
out="$(guard_call localdb_guard_localdev 2>&1)"; code=$?
expect_code "good .env.localdev passes" 0 "$code" "$out"

grep -v '^NEXT_PUBLIC_SITE_URL=' "$APP/.env.localdev" > "$APP/x" && mv "$APP/x" "$APP/.env.localdev"
out="$(guard_call localdb_guard_localdev 2>&1)"; code=$?
expect_code "(e) .env.localdev missing a key that .env.local has is refused" 2 "$code" "$out"
case "$out" in *NEXT_PUBLIC_SITE_URL*) ok "(e) refusal names the missing key" ;; *) bad "(e) refusal names the missing key" "$out" ;; esac
no_ref_in "(f) parity refusal does not print the ref" "$out"

new_app
out="$(guard_call localdb_guard_localdev 2>&1)"; code=$?
expect_code "missing .env.localdev refused" 2 "$code" "$out"

new_app
write_good_localdev
sed -i.bak "s#^SUPABASE_URL=.*#SUPABASE_URL=$PROD_URL#" "$APP/.env.localdev"
out="$(guard_call localdb_guard_localdev 2>&1)"; code=$?
expect_code "(b) .env.localdev pointing at production refused" 2 "$code" "$out"
no_ref_in "(f) that refusal does not print the ref" "$out"

new_app
write_good_localdev
echo "SOME_OTHER_URL=https://elsewhere.example" >> "$APP/.env.localdev"
out="$(guard_call localdb_guard_localdev 2>&1)"; code=$?
expect_code "(d) any *_URL in .env.localdev must be loopback" 2 "$code" "$out"

new_app
write_good_localdev
echo "SNEAKY=$PROD_POOLER" >> "$APP/.env.localdev"
out="$(guard_call localdb_guard_localdev 2>&1)"; code=$?
expect_code "(b) any value carrying the production ref refused" 2 "$code" "$out"
no_ref_in "(f) that refusal does not print the ref" "$out"

echo "scripts: refuse production BEFORE any network/docker/supabase/node call"
for script in up.sh reset.sh env.sh down.sh dev.sh; do
  if [ ! -f "$HERE/$script" ]; then bad "(g) $script exists"; continue; fi

  new_app
  write_good_localdev
  out="$(run_isolated SUPABASE_URL="$PROD_URL" bash "$HERE/$script" 2>&1)"; code=$?
  if [ "$code" != 0 ] && [ ! -e "$MARKER" ]; then ok "(g) $script: exported prod SUPABASE_URL refused, nothing ran"
  else bad "(g) $script: exported prod SUPABASE_URL refused, nothing ran" "exit=$code marker=$(cat "$MARKER" 2>/dev/null)"; fi
  no_ref_in "(f) $script refusal does not print the ref" "$out"

  new_app
  write_good_localdev
  out="$(run_isolated DATABASE_URL="$PROD_POOLER" bash "$HERE/$script" 2>&1)"; code=$?
  if [ "$code" != 0 ] && [ ! -e "$MARKER" ]; then ok "(g) $script: exported prod DATABASE_URL refused, nothing ran"
  else bad "(g) $script: exported prod DATABASE_URL refused, nothing ran" "exit=$code marker=$(cat "$MARKER" 2>/dev/null)"; fi

  new_app
  write_good_localdev
  sed -i.bak "s#^DATABASE_URL=.*#DATABASE_URL=$PROD_POOLER#" "$APP/.env.localdev"
  out="$(run_isolated bash "$HERE/$script" 2>&1)"; code=$?
  if [ "$code" != 0 ] && [ ! -e "$MARKER" ]; then ok "(g) $script: prod value in .env.localdev refused, nothing ran"
  else bad "(g) $script: prod value in .env.localdev refused, nothing ran" "exit=$code marker=$(cat "$MARKER" 2>/dev/null)"; fi
  no_ref_in "(f) $script refusal does not print the ref" "$out"
done

new_app
write_good_localdev
grep -v '^NEXT_PUBLIC_SITE_URL=' "$APP/.env.localdev" > "$APP/x" && mv "$APP/x" "$APP/.env.localdev"
out="$(run_isolated bash "$HERE/dev.sh" 2>&1)"; code=$?
if [ "$code" != 0 ] && [ ! -e "$MARKER" ]; then ok "(g) dev.sh: parity gap refused before node/npx ran"
else bad "(g) dev.sh: parity gap refused before node/npx ran" "exit=$code marker=$(cat "$MARKER" 2>/dev/null)"; fi

echo "env.sh: writes .env.localdev from supabase status"
new_app
cp "$FAKE_PROD" "$APP/.env.local"
before="$(cksum < "$APP/.env.local")"
cat > "$SHIMS/supabase" <<EOF
#!/usr/bin/env bash
echo "supabase \$*" >> "$MARKER"
if [ "\$1 \$2 \$3" = "status -o env" ]; then cat "$FIXTURES/supabase-status.env"; fi
EOF
out="$(run_isolated POTLUCK_PROD_ENV_FILE="$APP/.env.local" bash "$HERE/env.sh" 2>&1)"; code=$?
expect_code "env.sh succeeds against a local stack" 0 "$code" "$out"
if [ -f "$APP/.env.localdev" ]; then
  for want in "NEXT_PUBLIC_SUPABASE_URL=http://127.0.0.1:54321" "SUPABASE_URL=http://127.0.0.1:54321" \
              "NEXT_PUBLIC_SUPABASE_ANON_KEY=local-anon-jwt" "SUPABASE_SERVICE_ROLE_KEY=local-service-jwt" \
              "DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:54322/postgres" \
              "NEXT_PUBLIC_SITE_URL=http://localhost:3100" "API_PORT=8011"; do
    if grep -qx "$want" "$APP/.env.localdev"; then ok "env.sh wrote $want"; else bad "env.sh wrote $want" "$(cat "$APP/.env.localdev")"; fi
  done
  mode="$(stat -f '%Lp' "$APP/.env.localdev" 2>/dev/null || stat -c '%a' "$APP/.env.localdev")"
  expect_code "env.sh: .env.localdev is mode 600" 600 "$mode" ""
else
  bad "env.sh wrote .env.localdev" "$out"
fi
if [ "$(cksum < "$APP/.env.local")" = "$before" ]; then ok "env.sh never touches .env.local"; else bad "env.sh never touches .env.local"; fi

echo "EXTRA_FLAG=1" >> "$APP/.env.localdev"
out="$(run_isolated POTLUCK_PROD_ENV_FILE="$APP/.env.local" bash "$HERE/env.sh" 2>&1)"; code=$?
if grep -qx "EXTRA_FLAG=1" "$APP/.env.localdev"; then ok "env.sh keeps hand-added keys on rerun"; else bad "env.sh keeps hand-added keys on rerun" "$out"; fi

new_app
sed "s#^API_URL=.*#API_URL=\"$PROD_URL\"#" "$FIXTURES/supabase-status.env" > "$APP/status.env"
cat > "$SHIMS/supabase" <<EOF
#!/usr/bin/env bash
if [ "\$1 \$2 \$3" = "status -o env" ]; then cat "$APP/status.env"; fi
EOF
out="$(run_isolated bash "$HERE/env.sh" 2>&1)"; code=$?
expect_code "env.sh refuses a non-loopback API_URL from supabase status" 2 "$code" "$out"
if [ ! -e "$APP/.env.localdev" ]; then ok "env.sh wrote nothing on refusal"; else bad "env.sh wrote nothing on refusal"; fi
no_ref_in "(f) env.sh refusal does not print the ref" "$out"

echo "dev.sh: exported local env beats a prod-looking .env.local"
new_app
cp "$FAKE_PROD" "$APP/.env.local"
write_good_localdev
cat > "$SHIMS/npx" <<EOF
#!/usr/bin/env bash
{ echo "ARGS=\$*"; env; } > "$APP/npx.env"
EOF
out="$(run_isolated POTLUCK_PROD_ENV_FILE="$APP/.env.local" bash "$HERE/dev.sh" 2>&1)"; code=$?
expect_code "dev.sh runs with a good .env.localdev" 0 "$code" "$out"
if [ -f "$APP/npx.env" ]; then
  for want in "NEXT_PUBLIC_SUPABASE_URL=http://127.0.0.1:54321" "SUPABASE_URL=http://127.0.0.1:54321" \
              "DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:54322/postgres" "API_PORT=8011"; do
    if grep -qx "$want" "$APP/npx.env"; then ok "dev.sh exports $want"; else bad "dev.sh exports $want"; fi
  done
  if grep -q "^ARGS=.*next dev -p 3100" "$APP/npx.env"; then ok "dev.sh starts Next on 3100"; else bad "dev.sh starts Next on 3100" "$(grep ^ARGS "$APP/npx.env")"; fi
  if grep -q "^ARGS=.*--env-file .env.localdev" "$APP/npx.env"; then ok "dev.sh points uvicorn at .env.localdev"; else bad "dev.sh points uvicorn at .env.localdev"; fi
  if grep -q "^ARGS=.*env-file .env.local\( \|\"\|$\)" "$APP/npx.env"; then bad "dev.sh never loads .env.local into uvicorn"; else ok "dev.sh never loads .env.local into uvicorn"; fi
  if grep -q "$FAKE_REF" "$APP/npx.env"; then bad "dev.sh environment carries no production value"; else ok "dev.sh environment carries no production value"; fi
else
  bad "dev.sh reached npx" "$out"
fi

echo
echo "$PASS passed, $FAIL failed"
[ "$FAIL" = 0 ]
