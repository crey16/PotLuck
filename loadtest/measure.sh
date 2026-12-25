#!/usr/bin/env bash
# The whole measured run (EXPLAINER.md "Runbook", step 5) as one command, on
# the LOCAL k3d cluster with the loadtest overlay already applied, seeded and
# observed (steps 1–4). Never a cloud cluster, never Supabase.
#
#   loadtest/measure.sh --dry                 # 1-VU smoke: health drill play → results/scratch/dry-*
#   loadtest/measure.sh                       # measured: 10/25/50/100 VUs → results/runs/<stamp>-*
#   loadtest/measure.sh drill                 # measured, one scenario
#
# Per scenario: a 20s 1-VU warm-up (JWKS fetch, pool open; written to
# scratch, never reported) → wait for the HPA to be back at 1 replica so the
# scale-out is visible → the run, with hpa-log.sh recording → prom-export.mjs
# (BEFORE teardown: Prometheus is an emptyDir) → report.mjs with the replicas
# column.
#
# Before the first scenario it: refuses a non-local kube context or an api
# not wired to the in-cluster postgres + stand-in issuer; refuses battery
# power for a measured run; holds `caffeinate` for its own lifetime; opens the
# Prometheus port-forward if it is not already open; re-mints one account per
# VU (fresh 3h tokens); and writes environment.md.
#
# Measured defaults: LEVELS=10,25,50,100 STEP_S=180 GAP_S=30 THINK_S=1, about
# 15 min per scenario plus up to ~4 min of HPA scale-down between scenarios:
# ~55 min for health+drill+play. Override any of LEVELS/STEP_S/GAP_S/THINK_S/LABEL
# from the environment. k6 exit 99 (a threshold breached past the knee) is
# expected in a measured run and a failure in --dry; any 401/409 mid-run makes
# the run invalid (results/verdict.mjs); failures make the script exit 1 at the end.
set -uo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
root="$(cd "$here/.." && pwd)"
NS=potluck
PROM_PORT=19090

mode=measured
if [[ "${1:-}" == "--dry" ]]; then mode=dry; shift; fi
scenarios=("$@")
[[ ${#scenarios[@]} -eq 0 ]] && scenarios=(health drill play)
for s in "${scenarios[@]}"; do
  [[ -f "$here/scenarios/$s.js" ]] || { echo "unknown scenario '$s'" >&2; exit 2; }
done

if [[ $mode == dry ]]; then
  : "${LEVELS:=1}" "${STEP_S:=20}" "${GAP_S:=5}" "${THINK_S:=1}"
  : "${LABEL:=DRY RUN (1 VU smoke test, not a measurement)}"
else
  : "${LEVELS:=10,25,50,100}" "${STEP_S:=180}" "${GAP_S:=30}" "${THINK_S:=1}"
  : "${LABEL:=laptop k3d (M4 Pro, Docker VM 12 CPU/7.75 GiB), api HPA 1-4, 2 DB conns/pod, THINK_S=1, local data}"
fi
export LEVELS STEP_S GAP_S THINK_S LABEL
export BASE_URL="${BASE_URL:-http://localhost:8088}"
# Local only, by construction: the k3d Ingress on this machine.
[[ "$BASE_URL" =~ ^http://(localhost|127\.0\.0\.1)(:[0-9]+)?/?$ ]] \
  || { echo "[measure] refusing: BASE_URL must be http://localhost or http://127.0.0.1 (got $BASE_URL)" >&2; exit 1; }
export TOKENS_FILE="$here/tokens/tokens.json"
max_vus="$(tr ',' '\n' <<<"$LEVELS" | sort -n | tail -1)"

say() { printf '\n[measure %s] %s\n' "$(date -u +%H:%M:%SZ)" "$*"; }
die() { echo "[measure] refusing: $*" >&2; exit 1; }

# --- guards: local cluster, api wired to throwaway postgres + stand-in issuer
ctx="$(kubectl config current-context 2>/dev/null)"
case "$ctx" in
  k3d-*|kind-*|docker-desktop|minikube) ;;
  *) die "current context '$ctx' does not look like a local cluster" ;;
esac
db_url="$(kubectl -n $NS get secret potluck-api -o jsonpath='{.data.DATABASE_URL}' | base64 -d)"
[[ "$db_url" == postgresql://*@postgres:5432/* ]] || die "the api's DATABASE_URL is not the in-cluster postgres"
unset db_url
[[ "$(kubectl -n $NS get deploy api -o jsonpath='{.spec.template.spec.containers[0].env[?(@.name=="SUPABASE_URL")].value}')" == "http://loadtest-issuer:8080" ]] \
  || die "the api's SUPABASE_URL is not the stand-in issuer (apply loadtest/k8s)"
if [[ $mode == measured ]]; then
  pmset -g batt 2>/dev/null | grep -q "AC Power" || die "not on AC power; a measured run must not depend on the battery"
fi

# --- hold the machine awake for exactly as long as this script runs
caffeinate -dimsu -w $$ &

# --- cleanup first, so nothing started below can be orphaned by a `die`
pf=""
hpa=""
cleanup() { [[ -n "$hpa" ]] && kill "$hpa" 2>/dev/null; [[ -n "$pf" ]] && kill "$pf" 2>/dev/null; true; }
trap cleanup EXIT

# --- Prometheus port-forward (needed by prom-export.mjs)
if ! curl -sf "localhost:$PROM_PORT/-/ready" >/dev/null; then
  kubectl -n $NS port-forward svc/prometheus "$PROM_PORT:9090" >/dev/null 2>&1 & pf=$!
  for _ in $(seq 20); do curl -sf "localhost:$PROM_PORT/-/ready" >/dev/null && break; sleep 0.5; done
  curl -sf "localhost:$PROM_PORT/-/ready" >/dev/null || die "Prometheus is not reachable on localhost:$PROM_PORT"
fi

# --- fresh accounts + tokens, one per VU at the highest level
say "minting $max_vus accounts / tokens (3h)"
# grep only filters kubectl's last-applied warning; `|| true` so an all-filtered
# output is not a failure. pipefail still carries node's own exit status.
node "$here/tokens/mint-local.mjs" --count "$max_vus" --ttl-hours 3 2>&1 | { grep -v last-applied || true; } \
  || die "mint-local failed"

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
if [[ $mode == dry ]]; then out_root="$here/results/scratch"; prefix="dry-"; else out_root="$here/results/runs"; prefix="$stamp-"; fi
mkdir -p "$out_root" "$here/results/scratch"

# --- environment record (goes next to the runs; values only, no secrets)
env_md="$out_root/${prefix}environment.md"
{
  echo "# Environment, $stamp ($mode)"
  echo
  echo '```'
  echo "git:        $(git -C "$root" rev-parse --short HEAD) ($(git -C "$root" status --porcelain | wc -l | tr -d ' ') uncommitted paths)"
  echo "power:      $(pmset -g batt 2>/dev/null | head -1)"
  echo "uptime:     $(uptime)"
  echo "host:       $(sysctl -n machdep.cpu.brand_string 2>/dev/null), $(sysctl -n hw.ncpu) cpus, $(( $(sysctl -n hw.memsize) / 1073741824 )) GiB"
  echo "docker vm:  $(docker info --format '{{.NCPU}} cpus, {{.MemTotal}} B')"
  echo "k6:         $(k6 version 2>&1 | head -1)"
  echo "k3d:        $(k3d version 2>&1 | head -1)"
  echo "k3s:        $(kubectl get nodes -o jsonpath='{.items[0].status.nodeInfo.kubeletVersion}')"
  echo "api image:  $(kubectl -n $NS get pod -l app.kubernetes.io/name=api -o jsonpath='{.items[0].status.containerStatuses[0].imageID}')"
  echo "levels:     LEVELS=$LEVELS STEP_S=$STEP_S GAP_S=$GAP_S THINK_S=$THINK_S"
  echo "neighbours (other containers in the Docker VM):"
  docker ps --format '  {{.Names}}\t{{.Image}}' | grep -v 'k3d-potluck' || echo "  (none)"
  echo '```'
} > "$env_md"
say "wrote $env_md"

hpa_replicas() { kubectl -n $NS get hpa api -o jsonpath='{.status.currentReplicas}'; }
reset_hpa() {
  local waited=0
  until [[ "$(hpa_replicas)" == 1 ]]; do
    (( waited >= 600 )) && { echo "[measure] HPA still at $(hpa_replicas) after 10 min" >&2; return 1; }
    sleep 10; waited=$((waited + 10))
  done
}

failed=()
for s in "${scenarios[@]}"; do
  say "$s: warm-up (1 VU, 20s, not recorded)"
  OUT_DIR="$here/results/scratch/warm-$s" LEVELS=1 STEP_S=20 GAP_S=0 LABEL="warm-up" \
    "$here/run.sh" "$s" >"$here/results/scratch/warm-$s.log" 2>&1 \
    || { echo "[measure] $s warm-up failed; see results/scratch/warm-$s.log" >&2; failed+=("$s(warm-up)"); continue; }

  say "$s: waiting for the HPA to be at 1 replica (now $(hpa_replicas))"
  reset_hpa || { failed+=("$s(hpa-reset)"); continue; }

  dir="$out_root/$prefix$s"
  rm -rf "$dir"; mkdir -p "$dir"
  "$here/hpa-log.sh" >"$dir/hpa.tsv" 2>"$here/results/scratch/hpa-$s.err" & hpa=$!
  say "$s: LEVELS=$LEVELS STEP_S=$STEP_S GAP_S=$GAP_S → $dir"
  # k6's console (incl. the scenarios' 401/409 messages) is kept next to the run.
  OUT_DIR="$dir" "$here/run.sh" "$s" 2>&1 | tee "$dir/k6.log"
  status=${PIPESTATUS[0]}
  kill "$hpa" 2>/dev/null; wait "$hpa" 2>/dev/null; hpa=""
  # Valid run? 0 ok; 99 ok only in a measured run (past the knee); any
  # 401/409 (summary counter or k6.log) invalidates it. results/verdict.mjs.
  if v="$(node "$here/results/verdict.mjs" "$dir" "$mode" "$status" 2>&1)"; then
    say "$s: k6 exit $status: $v"
  else
    say "$s: k6 exit $status: $v"; failed+=("$s(invalid run, k6 $status)")
  fi
  node "$here/results/prom-export.mjs" "$dir" --prom "http://localhost:$PROM_PORT" || failed+=("$s(prom-export)")
  if [[ -s "$dir/summary.json" ]]; then
    node "$here/results/report.mjs" "$dir/summary.json" || failed+=("$s(report)")
  else
    failed+=("$s(no summary)")
  fi
done

say "done: ${scenarios[*]} → $out_root/$prefix*"
if [[ ${#failed[@]} -gt 0 ]]; then echo "[measure] FAILED: ${failed[*]}" >&2; exit 1; fi
