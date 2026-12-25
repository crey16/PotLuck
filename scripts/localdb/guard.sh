# shellcheck shell=bash
# Production guard for the local Supabase stack. SOURCE this file; do not run it.
#
# Every script in scripts/localdb/ sources this and calls a guard function
# BEFORE it runs docker, supabase, curl, psql, node or anything else that could
# reach a database. The guard is pure bash string handling: it makes no
# network call of its own.
#
# Rules (any failure exits 2):
#   1. Allowlist. Every database/API target (SUPABASE_URL, NEXT_PUBLIC_SUPABASE_URL,
#      DATABASE_URL, DIRECT_URL, API_URL, and any *_URL in .env.localdev) must
#      have the host 127.0.0.1, localhost or ::1.
#   2. Denylist. The production hosts and project ref are read at runtime, in
#      memory only, from the production env file(s) (.env.local by default).
#      Any target or .env.localdev value containing one of them is refused.
#      Values are never printed - only variable names.
#   3. Parity. Every variable NAME defined in the production env file(s) must
#      also be defined in .env.localdev, so nothing can fall through from
#      .env.local to the dev server and point it at production.
#   4. If no production env file exists, rule 1 still applies on its own.
#
# Test hooks (used by guard.test.sh):
#   POTLUCK_APP_ROOT       app checkout to operate on (default: this repo)
#   POTLUCK_PROD_ENV_FILE  the only production env file to read (default: the
#                          .env* files Next loads, plus the main checkout's
#                          .env.local when running from a git worktree)

LOCALDB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOCALDB_TARGET_KEYS="NEXT_PUBLIC_SUPABASE_URL SUPABASE_URL DATABASE_URL DIRECT_URL API_URL"
LOCALDB_PROD_MARKERS=""
LOCALDB_PROD_MARKERS_LOADED=""

localdb_app_root() {
  if [ -n "${POTLUCK_APP_ROOT:-}" ]; then
    printf '%s\n' "$POTLUCK_APP_ROOT"
  else
    (cd "$LOCALDB_DIR/../.." && pwd)
  fi
}

# The main checkout. In a git worktree, .git is a file "gitdir: <main>/.git/worktrees/<name>".
localdb_common_root() {
  local app gitfile gitdir
  app="$(localdb_app_root)"
  gitfile="$app/.git"
  if [ -f "$gitfile" ]; then
    gitdir="$(sed -n 's/^gitdir: //p' "$gitfile" | head -n 1)"
    case "$gitdir" in
      */.git/worktrees/*) printf '%s\n' "${gitdir%/.git/worktrees/*}"; return ;;
    esac
  fi
  printf '%s\n' "$app"
}

localdb_prod_env_files() {
  if [ -n "${POTLUCK_PROD_ENV_FILE:-}" ]; then
    printf '%s\n' "$POTLUCK_PROD_ENV_FILE"
    return
  fi
  local app common f
  app="$(localdb_app_root)"
  common="$(localdb_common_root)"
  for f in .env.local .env.development.local .env.development .env; do
    printf '%s\n' "$app/$f"
  done
  if [ "$common" != "$app" ]; then
    printf '%s\n' "$common/.env.local"
  fi
}

_localdb_die() {
  printf 'localdb guard: REFUSED: %s\n' "$1" >&2
  printf 'localdb guard: nothing was started. See scripts/localdb/README.md.\n' >&2
  exit 2
}

_localdb_lower() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]'; }

# Print "NAME" lines for every assignment in an env file.
_localdb_env_names() {
  sed -n -E 's/^[[:space:]]*(export[[:space:]]+)?([A-Za-z_][A-Za-z0-9_]*)=.*/\2/p' "$1"
}

# Print the value of NAME in an env file, without surrounding quotes.
_localdb_env_value() {
  local v
  v="$(sed -n -E "s/^[[:space:]]*(export[[:space:]]+)?$2=(.*)$/\\2/p" "$1" | tail -n 1)"
  v="${v%$'\r'}"
  case "$v" in
    \"*\") v="${v#\"}"; v="${v%\"}" ;;
    \'*\') v="${v#\'}"; v="${v%\'}" ;;
  esac
  printf '%s' "$v"
}

# Host of a URL or DSN, lowercased. Empty if the value has no scheme.
_localdb_host() {
  local v rest authority hostport
  v="$(_localdb_lower "$1")"
  case "$v" in *://*) ;; *) return 0 ;; esac
  rest="${v#*://}"
  authority="${rest%%[/?#]*}"
  hostport="${authority##*@}"
  case "$hostport" in
    \[*\]*) hostport="${hostport#\[}"; printf '%s' "${hostport%%\]*}" ;;
    *) printf '%s' "${hostport%%:*}" ;;
  esac
}

# Every host a URL/DSN would connect to, one per line, lowercased. Covers
# libpq multi-host authorities (h1:p1,h2:p2) and host=/hostaddr= query
# parameters. Prints "!invalid" for shapes that parsers disagree on: a
# backslash or more than one '@' in the authority, or an empty host.
_localdb_hosts() {
  local v rest authority hostport query item key val old_ifs
  v="$(_localdb_lower "$1")"
  case "$v" in *://*) ;; *) return 0 ;; esac
  rest="${v#*://}"
  authority="${rest%%[/?#]*}"
  case "$authority" in
    *\\*|*@*@*) echo '!invalid'; return 0 ;;
  esac
  hostport="${authority##*@}"
  old_ifs="$IFS"; IFS=,
  for item in $hostport""; do
    case "$item" in
      \[*\]*) item="${item#\[}"; item="${item%%\]*}" ;;
      *) item="${item%%:*}" ;;
    esac
    if [ -z "$item" ]; then echo '!invalid'; else printf '%s\n' "$item"; fi
  done
  IFS="$old_ifs"
  case "$hostport" in *,) echo '!invalid' ;; esac
  case "$rest" in
    *\?*)
      query="${rest#*\?}"
      query="${query%%#*}"
      IFS='&'
      for item in $query; do
        key="${item%%=*}"
        val="${item#*=}"
        case "$key" in
          host|hostaddr)
            IFS=,
            for val in $val""; do
              val="${val#\[}"; val="${val%\]}"
              if [ -z "$val" ]; then echo '!invalid'; else printf '%s\n' "$val"; fi
            done
            IFS='&' ;;
        esac
      done
      IFS="$old_ifs" ;;
  esac
}

# Username part of a URL/DSN (before ':' or '@'), lowercased.
_localdb_user() {
  local v rest authority
  v="$(_localdb_lower "$1")"
  case "$v" in *://*) ;; *) return 0 ;; esac
  rest="${v#*://}"
  authority="${rest%%[/?#]*}"
  case "$authority" in
    *@*) authority="${authority%@*}"; printf '%s' "${authority%%:*}" ;;
  esac
}

_localdb_is_loopback() {
  case "$1" in
    127.0.0.1|localhost|::1) return 0 ;;
    *) return 1 ;;
  esac
}

_localdb_add_marker() {
  [ -n "$1" ] || return 0
  LOCALDB_PROD_MARKERS="$LOCALDB_PROD_MARKERS
$1"
}

# Collect production hosts and project refs from the production env file(s).
_localdb_load_prod_markers() {
  [ -n "$LOCALDB_PROD_MARKERS_LOADED" ] && return 0
  LOCALDB_PROD_MARKERS_LOADED=1
  local f key val host user label old_ifs
  while IFS= read -r f; do
    [ -f "$f" ] || continue
    for key in $LOCALDB_TARGET_KEYS; do
      val="$(_localdb_env_value "$f" "$key")"
      [ -n "$val" ] || continue
      user="$(_localdb_user "$val")"
      for host in $(_localdb_hosts "$val"); do
      if [ "$host" != '!invalid' ] && ! _localdb_is_loopback "$host"; then
        _localdb_add_marker "$host"
        case "$host" in
          *.supabase.co|*.supabase.com)
            old_ifs="$IFS"; IFS=.
            for label in $host; do
              case "$label" in
                [a-z0-9][a-z0-9][a-z0-9][a-z0-9][a-z0-9][a-z0-9][a-z0-9][a-z0-9][a-z0-9][a-z0-9][a-z0-9][a-z0-9][a-z0-9][a-z0-9][a-z0-9][a-z0-9][a-z0-9][a-z0-9][a-z0-9][a-z0-9])
                  _localdb_add_marker "$label" ;;
              esac
            done
            IFS="$old_ifs" ;;
        esac
      fi
      done
      case "$user" in
        postgres.?*) _localdb_add_marker "${user#postgres.}" ;;
      esac
    done
  done <<EOF
$(localdb_prod_env_files)
EOF
}

# Refuse if VALUE contains any production marker. LABEL is printed, VALUE never.
_localdb_check_markers() {
  local label="$1" v m
  _localdb_load_prod_markers
  v="$(_localdb_lower "$2")"
  while IFS= read -r m; do
    [ -n "$m" ] || continue
    case "$v" in
      *"$m"*) _localdb_die "$label matches the production project in .env.local" ;;
    esac
  done <<EOF
$LOCALDB_PROD_MARKERS
EOF
}

# localdb_guard_target LABEL VALUE - VALUE must be loopback and not production.
localdb_guard_target() {
  local label="$1" value="${2:-}" hosts host
  _localdb_check_markers "$label" "$value"
  hosts="$(_localdb_hosts "$value")"
  [ -n "$hosts" ] || _localdb_die "$label is not a loopback address (allowed hosts: 127.0.0.1, localhost, ::1)"
  while IFS= read -r host; do
    _localdb_is_loopback "$host" || \
      _localdb_die "$label is not a loopback address (every host must be 127.0.0.1, localhost or ::1; no userinfo tricks)"
  done <<EOF
$hosts
EOF
}

# Check the database/API targets in the current environment, if set.
localdb_guard_environment() {
  local key val
  for key in $LOCALDB_TARGET_KEYS; do
    eval "[ -n \"\${$key+x}\" ]" || continue
    eval "val=\"\${$key}\""
    localdb_guard_target "$key (exported in your shell)" "$val"
  done
}

_localdb_is_target_key() {
  case " $LOCALDB_TARGET_KEYS " in *" $1 "*) return 0 ;; esac
  case "$1" in *_URL) return 0 ;; esac
  return 1
}

# Check every value in an env file: *_URL / target keys must be loopback, and
# nothing may carry a production marker.
localdb_guard_env_file() {
  local file="$1" name val base
  base="$(basename "$file")"
  [ -f "$file" ] || _localdb_die "$base does not exist"
  while IFS= read -r name; do
    [ -n "$name" ] || continue
    val="$(_localdb_env_value "$file" "$name")"
    if _localdb_is_target_key "$name"; then
      localdb_guard_target "$name in $base" "$val"
    else
      _localdb_check_markers "$name in $base" "$val"
    fi
  done <<EOF
$(_localdb_env_names "$file")
EOF
}

# Every name in the production env file(s) must be defined in FILE.
localdb_guard_parity() {
  local file="$1" f name have
  have=" $(_localdb_env_names "$file" | tr '\n' ' ') "
  while IFS= read -r f; do
    [ -f "$f" ] || continue
    while IFS= read -r name; do
      [ -n "$name" ] || continue
      case "$have" in
        *" $name "*) ;;
        *) _localdb_die "$name is set in $(basename "$f") but not in .env.localdev, so the dev server would inherit the production value. Add $name to .env.localdev (a local value, or empty)." ;;
      esac
    done <<EOF2
$(_localdb_env_names "$f")
EOF2
  done <<EOF
$(localdb_prod_env_files)
EOF
}

# Full check of .env.localdev: values and parity. Used before starting the app.
localdb_guard_localdev() {
  local file
  file="$(localdb_app_root)/.env.localdev"
  [ -f "$file" ] || _localdb_die ".env.localdev does not exist - run scripts/localdb/up.sh first"
  localdb_guard_env_file "$file"
  localdb_guard_parity "$file"
}

# The coach's engine settings (#62) must not live in .env.localdev. dev.sh
# sources that file with `set -a` and uvicorn reads it with --env-file, so a
# value there would silently beat the ENGINE_URL / ENGINE_API_KEY that
# scripts/coach-e2e and scripts/coach-eval export for each run (and would keep
# the coach on in every dev:local session). Export them instead. Names only are
# printed, never values. ENGINE_MODEL (a cache label) is allowed.
localdb_guard_no_engine_in_localdev() {
  local file name found=""
  file="$(localdb_app_root)/.env.localdev"
  [ -f "$file" ] || return 0
  for name in $(_localdb_env_names "$file"); do
    case "$name" in
      ENGINE_URL|ENGINE_API_KEY) found="$found $name" ;;
    esac
  done
  [ -z "$found" ] || _localdb_die ".env.localdev defines$found. Remove it from .env.localdev (and keep it out of .env.local, whose names the parity rule copies into .env.localdev), then export it for the run instead: see \"Running the coach locally\" in scripts/localdb/README.md."
}

# What every script runs first: the shell environment, and .env.localdev if it exists.
localdb_guard_preflight() {
  local file
  localdb_guard_environment
  if [ -e "$(localdb_app_root)/supabase/.temp/project-ref" ]; then
    _localdb_die "supabase/ is linked to a remote project (supabase/.temp/project-ref exists). This setup is local-only: run 'supabase unlink' or delete that file."
  fi
  file="$(localdb_app_root)/.env.localdev"
  if [ -f "$file" ]; then
    localdb_guard_env_file "$file"
  fi
}
