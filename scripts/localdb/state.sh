# shellcheck shell=bash
# Shared local-stack state for every worktree. SOURCE this file.
#
# There is ONE local Supabase stack per machine (project potluck-local), so the
# things that must match it live in ONE place outside any checkout:
#
#   ${POTLUCK_LOCALDB_HOME:-~/.potluck-localdb}/   mode 700
#     signing_keys.json   private ES256 key local auth signs with   (600)
#     users.env           test-user emails and passwords            (600)
#     lock/               held while a script changes the stack
#
# Each worktree gets a copy of the key at supabase/signing_keys.json (the CLI
# reads it from there) and .env.localdev.users as a symlink to users.env.
# Nothing here rotates anything: only reset.sh asks for new passwords.

LOCALDB_STATE_DIR="${POTLUCK_LOCALDB_HOME:-$HOME/.potluck-localdb}"

localdb_state_dir() {
  (umask 077; mkdir -p "$LOCALDB_STATE_DIR")
  chmod 700 "$LOCALDB_STATE_DIR"
  printf '%s\n' "$LOCALDB_STATE_DIR"
}

# localdb_with_lock CMD... - run CMD while holding the machine-wide lock, so
# worktrees running up.sh/reset.sh at the same time take turns.
localdb_with_lock() {
  local dir lock pid waited=0
  dir="$(localdb_state_dir)"
  lock="$dir/lock"
  until mkdir "$lock" 2>/dev/null; do
    pid="$(cat "$lock/pid" 2>/dev/null || true)"
    if [ -n "$pid" ] && ! kill -0 "$pid" 2>/dev/null; then
      echo "localdb: removing a stale lock left by pid $pid" >&2
      rm -rf "$lock"
      continue
    fi
    if [ "$waited" = 0 ]; then echo "localdb: another worktree is changing the local stack; waiting..." >&2; fi
    waited=$((waited + 1))
    if [ "$waited" -gt 900 ]; then echo "localdb: gave up waiting for $lock" >&2; return 1; fi
    sleep 1
  done
  echo "$$" > "$lock/pid"
  # Called plainly (not via ||) so the caller's `set -e` still stops CMD at its
  # first failure; the EXIT trap releases the lock on that path too.
  LOCALDB_HELD_LOCK="$lock"
  trap 'rm -rf "$LOCALDB_HELD_LOCK"' EXIT
  "$@"
  rm -rf "$lock"
  trap - EXIT
}

# The private keys the RUNNING local auth container signs with (a JWK array),
# or nothing if the stack is not running.
localdb_running_signing_keys() {
  docker inspect supabase_auth_potluck-local --format '{{range .Config.Env}}{{println .}}{{end}}' 2>/dev/null \
    | sed -n 's/^GOTRUE_JWT_KEYS=//p' | head -n 1
}

# Make supabase/signing_keys.json in the current checkout equal the shared key.
# Order of truth: the running stack's key (it is what tokens are signed with,
# and what the CLI must use to mint the service keys) -> the shared key ->
# this checkout's key -> a newly generated one (only when nothing exists).
localdb_sync_signing_key() {
  local dir shared local_key running
  dir="$(localdb_state_dir)"
  shared="$dir/signing_keys.json"
  local_key="supabase/signing_keys.json"
  running="$(localdb_running_signing_keys)"
  case "$running" in
    \[*\"d\"*\])
      if [ "$(cat "$shared" 2>/dev/null)" != "$running" ]; then
        echo "localdb: adopting the running stack's signing key as the shared one ($shared)"
        (umask 077; printf '%s\n' "$running" > "$shared.tmp.$$" && mv "$shared.tmp.$$" "$shared")
      fi ;;
  esac
  if [ ! -s "$shared" ]; then
    if [ ! -s "$local_key" ]; then
      echo "localdb: generating the local ES256 signing key ($shared)"
      (umask 077; supabase gen signing-key --algorithm ES256 --append >/dev/null)
    else
      echo "localdb: adopting this checkout's signing key as the shared one ($shared)"
    fi
    (umask 077; cp "$local_key" "$shared")
  fi
  chmod 600 "$shared"
  if ! cmp -s "$shared" "$local_key" 2>/dev/null; then
    [ -e "$local_key" ] && echo "localdb: replacing supabase/signing_keys.json with the shared key"
    (umask 077; cp "$shared" "$local_key")
  fi
  chmod 600 "$local_key"
}

# Point .env.localdev.users in the current checkout at the shared users file.
# A regular file left by an older version is adopted if there is no shared one.
localdb_link_users() {
  local dir shared here
  dir="$(localdb_state_dir)"
  shared="$dir/users.env"
  here=".env.localdev.users"
  if [ -f "$here" ] && [ ! -L "$here" ] && [ ! -s "$shared" ]; then
    (umask 077; cp "$here" "$shared")
  fi
  if [ ! -e "$shared" ]; then
    (umask 077; : > "$shared")
  fi
  chmod 600 "$shared"
  ln -sfn "$shared" "$here"
}
