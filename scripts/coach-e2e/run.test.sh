#!/usr/bin/env bash
# Tests for scripts/coach-e2e/run.sh (#62): every refusal happens before the
# E2E starts, and the engine key never reaches output or an argv.
#
#   bash scripts/coach-e2e/run.test.sh       (part of npm run test:coach-e2e)
#
# Like scripts/localdb/guard.test.sh: a throwaway app root, a FAKE production
# env file, and PATH shims for docker and node. No Docker, no network, no
# browser, no engine. The port checks use COACH_E2E_PORTS (a test hook) with
# a listener the test opens itself on a free high port.

set -u

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOCALDB="$HERE/../localdb"
FAKE_PROD="$LOCALDB/fixtures/fake-prod.env"
FAKE_REF="abcdefghijklmnopqrst"
PROD_URL="https://$FAKE_REF.supabase.co"

PASS=0
FAIL=0
SCRATCH="$(mktemp -d "${TMPDIR:-/tmp}/coach-e2e-test.XXXXXX")"
LISTENER_PID=""
cleanup() {
  [ -n "$LISTENER_PID" ] && kill "$LISTENER_PID" 2>/dev/null
  rm -rf "$SCRATCH"
}
trap cleanup EXIT

ok()  { PASS=$((PASS + 1)); printf '  ok   %s\n' "$1"; }
bad() { FAIL=$((FAIL + 1)); printf '  FAIL %s\n' "$1"; [ $# -gt 1 ] && printf '       %s\n' "$2"; }

# Free high ports for the "all free" case (nothing listens on them).
FREE_PORTS="$(python3 -c '
import socket
ps=[]
ss=[]
for _ in range(3):
    s=socket.socket(); s.bind(("127.0.0.1",0)); ps.append(s.getsockname()[1]); ss.append(s)
print(" ".join(map(str,ps)))
')"

# A fresh app root with shims, a good .env.localdev and a fake engine dir.
new_app() {
  APP="$(mktemp -d "$SCRATCH/app.XXXXXX")"
  mkdir -p "$APP/supabase" "$APP/scripts/coach-e2e"
  SHIMS="$APP/.shims"; MARKER="$APP/.marker"; mkdir -p "$SHIMS"
  # docker: answers the to_regclass probe with $DOCKER_ANSWER (default t).
  cat > "$SHIMS/docker" <<EOF
#!/usr/bin/env bash
echo "docker \$*" >> "$MARKER"
echo "\${DOCKER_ANSWER:-t}"
EOF
  # node: records argv and env, prints nothing.
  cat > "$SHIMS/node" <<EOF
#!/usr/bin/env bash
echo "node \$*" >> "$MARKER"
{ echo "ARGS=\$*"; env; } > "$APP/node.env"
EOF
  chmod +x "$SHIMS/docker" "$SHIMS/node"
  cat > "$APP/.env.localdev" <<'EOF'
NEXT_PUBLIC_SUPABASE_URL=http://127.0.0.1:54321
NEXT_PUBLIC_SUPABASE_ANON_KEY=local-anon
SUPABASE_URL=http://127.0.0.1:54321
SUPABASE_SERVICE_ROLE_KEY=local-service
DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:54322/postgres
NEXT_PUBLIC_SITE_URL=http://localhost:3100
API_PORT=8011
EOF
  ENGINE_DIR="$APP/engine"
  mkdir -p "$ENGINE_DIR/build" "$ENGINE_DIR/models/smollm2-1.7b-instruct-q8"
  printf '#!/bin/sh\nexit 0\n' > "$ENGINE_DIR/build/engine"; chmod +x "$ENGINE_DIR/build/engine"
}

run_e2e() { # VAR=value pairs, then nothing: runs run.sh isolated
  env -i PATH="$SHIMS:/usr/bin:/bin:/usr/sbin:/sbin" HOME="$HOME" TMPDIR="${TMPDIR:-/tmp}" \
    POTLUCK_APP_ROOT="$APP" POTLUCK_PROD_ENV_FILE="$FAKE_PROD" \
    COACH_E2E_ENGINE_DIR="$ENGINE_DIR" COACH_E2E_PORTS="$FREE_PORTS" \
    "$@" bash "$HERE/run.sh"
}

refused() { # name code
  if [ "$2" = 2 ] && ! grep -q '^node ' "$MARKER" 2>/dev/null; then ok "$1"
  else bad "$1" "exit=$2 marker=$(cat "$MARKER" 2>/dev/null)"; fi
}

echo "run.sh: production guard first"
new_app
out="$(run_e2e SUPABASE_URL="$PROD_URL" 2>&1)"; code=$?
refused "exported production SUPABASE_URL refused, nothing ran" "$code"
if [ ! -e "$MARKER" ]; then ok "  ...not even docker"; else bad "  ...not even docker" "$(cat "$MARKER")"; fi
case "$out" in *"$FAKE_REF"*) bad "refusal does not print the ref" ;; *) ok "refusal does not print the ref" ;; esac

new_app
sed -i.bak "s#^DATABASE_URL=.*#DATABASE_URL=postgresql://u:p@db.example.com:5432/postgres#" "$APP/.env.localdev"
out="$(run_e2e 2>&1)"; code=$?
refused "non-loopback DATABASE_URL in .env.localdev refused" "$code"

new_app
rm "$APP/.env.localdev"
out="$(run_e2e 2>&1)"; code=$?
refused "missing .env.localdev refused" "$code"

new_app
touch "$APP/supabase/.temp-x"; mkdir -p "$APP/supabase/.temp"; echo "$FAKE_REF" > "$APP/supabase/.temp/project-ref"
out="$(run_e2e 2>&1)"; code=$?
refused "linked supabase/ refused" "$code"

echo "run.sh: engine settings"
for v in "http://engine.example:8090" "http://127.0.0.1:8090"; do
  new_app
  out="$(run_e2e ENGINE_URL="$v" 2>&1)"; code=$?
  refused "exported ENGINE_URL ($v) refused: the run sets its own" "$code"
done
new_app
out="$(run_e2e ENGINE_API_KEY=exported-secret-key 2>&1)"; code=$?
refused "exported ENGINE_API_KEY refused" "$code"
case "$out" in *exported-secret-key*) bad "that refusal does not print the key" ;; *) ok "that refusal does not print the key" ;; esac

for name in ENGINE_URL ENGINE_API_KEY; do
  new_app
  echo "$name=http://127.0.0.1:8090" >> "$APP/.env.localdev"
  out="$(run_e2e 2>&1)"; code=$?
  refused "$name in .env.localdev refused (dev.sh would let it win)" "$code"
  case "$out" in *"$name"*) ok "  ...and the refusal names it" ;; *) bad "  ...and the refusal names it" "$out" ;; esac
done

new_app
rm "$ENGINE_DIR/build/engine"
out="$(run_e2e 2>&1)"; code=$?
refused "missing engine binary refused" "$code"
case "$out" in *"$HOME"*) bad "  ...without printing the home path" "$out" ;; *) ok "  ...without printing the home path" ;; esac

new_app
rmdir "$ENGINE_DIR/models/smollm2-1.7b-instruct-q8"
out="$(run_e2e 2>&1)"; code=$?
refused "missing model dir refused" "$code"

echo "run.sh: ports"
new_app
BUSY="$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1])')"
python3 -c "
import socket,time
s=socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(('127.0.0.1',$BUSY)); s.listen(5); time.sleep(60)" &
LISTENER_PID=$!
for _ in 1 2 3 4 5 6 7 8 9 10; do (exec 3<>"/dev/tcp/127.0.0.1/$BUSY") 2>/dev/null && break; sleep 0.2; done
set -- $FREE_PORTS
out="$(run_e2e COACH_E2E_PORTS="$1 $BUSY" 2>&1)"; code=$?
refused "a busy port refused" "$code"
case "$out" in *"$BUSY"*) ok "  ...and the refusal names the port" ;; *) bad "  ...and the refusal names the port" "$out" ;; esac
kill "$LISTENER_PID" 2>/dev/null; LISTENER_PID=""

echo "run.sh: local schema"
new_app
out="$(run_e2e DOCKER_ANSWER=f 2>&1)"; code=$?
refused "coach_explanations missing locally refused" "$code"
case "$out" in *0017*) ok "  ...and the refusal points at 0017" ;; *) bad "  ...and the refusal points at 0017" "$out" ;; esac

new_app
rm "$SHIMS/docker"; printf '#!/bin/sh\nexit 1\n' > "$SHIMS/docker"; chmod +x "$SHIMS/docker"
out="$(run_e2e 2>&1)"; code=$?
refused "stack not running (docker exec fails) refused" "$code"

echo "run.sh: happy path"
new_app
out="$(run_e2e 2>&1)"; code=$?
if [ "$code" = 0 ] && grep -q '^node ' "$MARKER"; then ok "all checks pass: node runs e2e.mjs"; else bad "all checks pass: node runs e2e.mjs" "exit=$code out=$out"; fi
if grep -q "^ARGS=.*scripts/coach-e2e/e2e.mjs" "$APP/node.env" 2>/dev/null; then ok "node is given e2e.mjs"; else bad "node is given e2e.mjs" "$(grep ^ARGS "$APP/node.env" 2>/dev/null)"; fi
if grep -q "to_regclass" "$MARKER" && grep -q "supabase_db_potluck-local" "$MARKER"; then ok "schema probe runs in the local db container"; else bad "schema probe runs in the local db container" "$(cat "$MARKER")"; fi
KEYFILE="$APP/scripts/coach-e2e/.local/engine.key"
if [ -s "$KEYFILE" ]; then
  ok "key file written"
  KEY="$(cat "$KEYFILE")"
  case "$KEY" in *[!0-9a-f]*) bad "key is hex" "$KEY" ;; *) [ "${#KEY}" = 32 ] && ok "key is 32 hex chars" || bad "key is 32 hex chars" ;; esac
  mode="$(stat -f '%Lp' "$KEYFILE" 2>/dev/null || stat -c '%a' "$KEYFILE")"
  [ "$mode" = 600 ] && ok "key file is mode 600" || bad "key file is mode 600" "$mode"
  dmode="$(stat -f '%Lp' "$(dirname "$KEYFILE")" 2>/dev/null || stat -c '%a' "$(dirname "$KEYFILE")")"
  [ "$dmode" = 700 ] && ok ".local is mode 700" || bad ".local is mode 700" "$dmode"
  case "$out" in *"$KEY"*) bad "key never printed" ;; *) ok "key never printed" ;; esac
  if grep "^ARGS=" "$APP/node.env" | grep -q "$KEY"; then bad "key not in node's argv"; else ok "key not in node's argv"; fi
  if grep -v "^ARGS=" "$APP/node.env" | grep -q "=$KEY\$"; then bad "key not in node's environment (it reads the file)"; else ok "key not in node's environment (it reads the file)"; fi
  if grep -qx "COACH_E2E_KEY_FILE=$KEYFILE" "$APP/node.env"; then ok "node gets the key FILE path"; else bad "node gets the key FILE path" "$(grep COACH_E2E "$APP/node.env")"; fi
else
  bad "key file written" "$out"
fi
if grep -q '^ENGINE_URL=\|^ENGINE_API_KEY=' "$APP/node.env"; then bad "node gets no ENGINE_* (e2e.mjs sets them per child)"; else ok "node gets no ENGINE_* (e2e.mjs sets them per child)"; fi
if grep -qx "COACH_E2E_ENGINE_DIR=$ENGINE_DIR" "$APP/node.env"; then ok "node gets the engine dir"; else bad "node gets the engine dir"; fi

KEY1="$(cat "$KEYFILE" 2>/dev/null)"
out="$(run_e2e 2>&1)"
KEY2="$(cat "$KEYFILE" 2>/dev/null)"
if [ -n "$KEY1" ] && [ "$KEY1" != "$KEY2" ]; then ok "every run gets a fresh key"; else bad "every run gets a fresh key"; fi

echo
echo "$PASS passed, $FAIL failed"
[ "$FAIL" = 0 ]
