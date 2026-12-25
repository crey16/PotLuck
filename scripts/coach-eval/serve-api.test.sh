#!/usr/bin/env bash
# Tests for serve-api.sh, in the style of scripts/localdb/guard.test.sh.
#
#   bash scripts/coach-eval/serve-api.test.sh
#
# Runs against a throwaway app root and the FAKE production env file
# (scripts/localdb/fixtures/fake-prod.env). uvicorn is a PATH shim that
# records its arguments; nothing touches the network, the real .env.local or
# the real .env.localdev.

set -u

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOCALDB="$HERE/../localdb"
FAKE_PROD="$LOCALDB/fixtures/fake-prod.env"
KEY="k3y-$(date +%s)-never-print-me"

PASS=0
FAIL=0
SCRATCH="$(mktemp -d "${TMPDIR:-/tmp}/serve-api-test.XXXXXX")"
trap 'rm -rf "$SCRATCH"; [ -n "${LISTENER:-}" ] && kill "$LISTENER" 2>/dev/null' EXIT

ok()  { PASS=$((PASS + 1)); printf '  ok   %s\n' "$1"; }
bad() { FAIL=$((FAIL + 1)); printf '  FAIL %s\n' "$1"; [ $# -gt 1 ] && printf '       %s\n' "$2"; }

new_app() {
  APP="$(mktemp -d "$SCRATCH/app.XXXXXX")"
  mkdir -p "$APP/supabase" "$APP/scripts"
  cp -R "$LOCALDB" "$APP/scripts/localdb"
  mkdir -p "$APP/scripts/coach-eval"
  cp "$HERE/serve-api.sh" "$APP/scripts/coach-eval/serve-api.sh"
  SHIMS="$APP/.shims"
  MARKER="$APP/.marker"
  mkdir -p "$SHIMS"
  cat > "$SHIMS/uvicorn" <<EOF
#!/usr/bin/env bash
echo "uvicorn \$*" >> "$MARKER"
[ -n "\${ENGINE_API_KEY:-}" ] && echo "key-present" >> "$MARKER"
echo "ENGINE_URL=\${ENGINE_URL:-}" >> "$MARKER"
echo "DATABASE_URL=\${DATABASE_URL:-}" >> "$MARKER"
exit 0
EOF
  chmod +x "$SHIMS/uvicorn"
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

# serve VAR=value... -- runs serve-api.sh with a clean environment.
serve() {
  env -i PATH="$SHIMS:/usr/bin:/bin:/usr/sbin:/sbin" HOME="$HOME" TMPDIR="${TMPDIR:-/tmp}" \
    POTLUCK_APP_ROOT="$APP" POTLUCK_PROD_ENV_FILE="$FAKE_PROD" COACH_EVAL_API_PORT="${PORT_UNDER_TEST:-18011}" \
    "$@" bash "$APP/scripts/coach-eval/serve-api.sh" test-run
}

expect_code() { if [ "$3" = "$2" ]; then ok "$1"; else bad "$1" "expected exit $2, got $3: $4"; fi; }
no_key_in() { case "$2" in *"$KEY"*) bad "$1" "the key was printed" ;; *) ok "$1" ;; esac; }
no_uvicorn() { if [ -s "$MARKER" ]; then bad "$1" "uvicorn ran: $(cat "$MARKER")"; else ok "$1"; fi; }

echo "serve-api: refusals"
new_app
for url in "http://192.168.1.20:8090" "https://engine.example.com" "http://127.0.0.1.evil.example:8090" \
           "http://a@b@127.0.0.1:8090" ""; do
  rm -f "$MARKER"
  out="$(serve ENGINE_URL="$url" ENGINE_API_KEY="$KEY" 2>&1)"; code=$?
  expect_code "non-loopback ENGINE_URL refused: '$url'" 2 "$code" "$out"
  no_uvicorn "  ...and uvicorn did not start"
  no_key_in "  ...and the key was not printed" "$out"
done

rm -f "$MARKER"
out="$(serve ENGINE_URL="http://127.0.0.1:8090" ENGINE_API_KEY="" 2>&1)"; code=$?
expect_code "empty ENGINE_API_KEY refused" 2 "$code" "$out"
no_uvicorn "  ...and uvicorn did not start"

rm -f "$MARKER"
out="$(serve ENGINE_URL="http://127.0.0.1:8090" 2>&1)"; code=$?
expect_code "missing ENGINE_API_KEY refused" 2 "$code" "$out"

rm -f "$MARKER"
out="$(serve ENGINE_URL="http://127.0.0.1:8090" ENGINE_API_KEY="$KEY" \
  DATABASE_URL="postgresql://u:p@db.example.com/postgres" 2>&1)"; code=$?
expect_code "a production DATABASE_URL in the shell is refused" 2 "$code" "$out"
no_uvicorn "  ...and uvicorn did not start"

new_app
rm -f "$APP/.env.localdev"
out="$(serve ENGINE_URL="http://127.0.0.1:8090" ENGINE_API_KEY="$KEY" 2>&1)"; code=$?
expect_code "missing .env.localdev refused" 2 "$code" "$out"

echo "serve-api: busy port"
new_app
FREE_PORT="$(python3 -c 'import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()')"
python3 -c "import socket,time; s=socket.socket(); s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(('127.0.0.1',$FREE_PORT)); s.listen(5); time.sleep(30)" &
LISTENER=$!
sleep 0.5
out="$(PORT_UNDER_TEST="$FREE_PORT" serve ENGINE_URL="http://127.0.0.1:8090" ENGINE_API_KEY="$KEY" 2>&1)"; code=$?
expect_code "busy port refused" 2 "$code" "$out"
no_uvicorn "  ...and uvicorn did not start"
kill "$LISTENER" 2>/dev/null; wait "$LISTENER" 2>/dev/null; LISTENER=""

echo "serve-api: success"
new_app
out="$(serve ENGINE_URL="http://127.0.0.1:8090" ENGINE_API_KEY="$KEY" 2>&1)"; code=$?
expect_code "loopback engine + key starts uvicorn" 0 "$code" "$out"
no_key_in "output does not contain the key" "$out"
marker="$(cat "$MARKER" 2>/dev/null)"
case "$marker" in
  *"uvicorn api.index:app --host 127.0.0.1 --port 18011"*) ok "uvicorn bound to loopback on the eval port" ;;
  *) bad "uvicorn bound to loopback on the eval port" "$marker" ;;
esac
case "$marker" in *--reload*) bad "no --reload" "$marker" ;; *) ok "no --reload" ;; esac
case "$marker" in *key-present*) ok "the key reaches uvicorn's environment" ;; *) bad "the key reaches uvicorn's environment" "$marker" ;; esac
case "$marker" in *"DATABASE_URL=postgresql://postgres:postgres@127.0.0.1:54322/postgres"*) ok ".env.localdev is exported" ;; *) bad ".env.localdev is exported" "$marker" ;; esac
case "$out" in *".local/api-test-run.log"*) ok "prints the log path" ;; *) bad "prints the log path" "$out" ;; esac
if [ -d "$APP/scripts/coach-eval/.local" ]; then ok "creates .local/"; else bad "creates .local/"; fi

echo "serve-api: key from a file"
new_app
printf '%s\n' "$KEY" > "$APP/keyfile"; chmod 600 "$APP/keyfile"
out="$(serve ENGINE_URL="http://127.0.0.1:8090" ENGINE_API_KEY_FILE="$APP/keyfile" 2>&1)"; code=$?
expect_code "ENGINE_API_KEY_FILE works" 0 "$code" "$out"
no_key_in "  ...and does not print the key" "$out"
case "$(cat "$MARKER")" in *key-present*) ok "  ...and the key reaches uvicorn" ;; *) bad "  ...and the key reaches uvicorn" ;; esac

echo
echo "$PASS passed, $FAIL failed"
[ "$FAIL" -eq 0 ]
