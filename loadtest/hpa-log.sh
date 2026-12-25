#!/usr/bin/env bash
# Timestamped log of the api HPA, one TSV row every INTERVAL_S seconds, until
# killed. `kubectl get hpa -w` prints no timestamps, so its output cannot be
# lined up with the k6 levels afterwards; this can.
#
#   loadtest/hpa-log.sh > "$dir/hpa.tsv" & hpa=$!
#   ... run the scenario ...
#   kill $hpa
#
# Columns: utc_iso current_replicas desired_replicas cpu_utilization_pct ready_api_pods
#   cpu_utilization_pct  the HPA's own reading (% of the 100m CPU request,
#                        averaged over api pods) — the number it scales on.
#                        Prometheus has no per-pod CPU (#20 runs no cAdvisor
#                        job), so this column is the run's CPU record.
#   NA                   the value was missing or kubectl failed that tick;
#                        the log keeps going rather than lose the run.
#
# Read-only (two `get`s per tick). Refuses unless kubectl points at a local
# cluster, with the same check as k8s/seed.sh.
#
# Env: INTERVAL_S (default 5), TICKS (stop after N rows; default: forever),
#      NS (default potluck).
set -uo pipefail

NS="${NS:-potluck}"
INTERVAL_S="${INTERVAL_S:-5}"
TICKS="${TICKS:-0}"

ctx="$(kubectl config current-context 2>/dev/null)"
case "$ctx" in
  k3d-*|kind-*|docker-desktop|minikube) ;;
  *) echo "refusing: current context '$ctx' does not look like a local cluster" >&2; exit 1 ;;
esac

na() { [[ "$1" =~ ^[0-9]+$ ]] && printf '%s' "$1" || printf 'NA'; }

printf 'utc_iso\tcurrent_replicas\tdesired_replicas\tcpu_utilization_pct\tready_api_pods\n'
n=0
while :; do
  now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  hpa="$(kubectl -n "$NS" get hpa api -o jsonpath='{.status.currentReplicas}|{.status.desiredReplicas}|{.status.currentMetrics[0].resource.current.averageUtilization}' 2>/dev/null)" || hpa=""
  ready="$(kubectl -n "$NS" get deploy api -o jsonpath='{.status.readyReplicas}' 2>/dev/null)" || ready=""
  # `|`, not a tab: tabs are IFS whitespace, so an empty middle field would
  # collapse and shift the columns.
  IFS='|' read -r cur des cpu <<<"$hpa"
  printf '%s\t%s\t%s\t%s\t%s\n' "$now" "$(na "${cur:-}")" "$(na "${des:-}")" "$(na "${cpu:-}")" "$(na "$ready")"
  n=$((n + 1))
  if [[ "$TICKS" -gt 0 && "$n" -ge "$TICKS" ]]; then break; fi
  sleep "$INTERVAL_S"
done
