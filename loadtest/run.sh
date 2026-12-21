#!/usr/bin/env bash
# Run one scenario, keep its summary + metadata, and render the report.
#
#   BASE_URL=http://localhost:8813 loadtest/run.sh health
#   BASE_URL=https://api.loadtest.example TOKENS_FILE=$PWD/loadtest/tokens/tokens.json \
#     LEVELS=10,25,50,100 STEP_S=120 LABEL="cluster, 2-6 api pods" loadtest/run.sh drill
#
# Output: $OUT_DIR (default loadtest/results/runs/<UTC stamp>-<scenario>/)
#   summary.json       k6 --summary-export
#   summary.meta.json  what was run, where, when, at which commit
#   summary.md / *.svg the report (results/report.mjs)
#
# Every k6 knob (LEVELS, STEP_S, GAP_S, THINK_S, PROFILE, P95_MS, P99_MS,
# ERROR_RATE, HEALTH_DB, ...) is read from the environment by lib/config.js.
# k6 exits 99 when a threshold is breached — expected on a run that goes past
# the knee — so this script still writes the report and then exits with k6's
# status.
set -uo pipefail

here="$(cd "$(dirname "$0")" && pwd)"
scenario="${1:-}"
if [[ -z "$scenario" || ! -f "$here/scenarios/$scenario.js" ]]; then
  echo "usage: BASE_URL=... $0 <$(cd "$here/scenarios" && ls *.js | sed 's/\.js$//' | paste -sd'|' -)>" >&2
  exit 2
fi
: "${BASE_URL:?set BASE_URL to the API origin under test (never production)}"

# Refuse before k6 even starts (k6 also refuses, in its init context).
node --input-type=module -e '
  import { checkTarget } from "'"$here"'/lib/guard.js";
  const v = checkTarget(process.env.BASE_URL, process.env);
  if (!v.ok) { console.error("[loadtest guard] REFUSING TO RUN. " + v.reason); process.exit(3); }
' || exit 3

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
out="${OUT_DIR:-$here/results/runs/$stamp-$scenario}"
mkdir -p "$out"
summary="$out/summary.json"
started="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

export K6_NO_USAGE_REPORT=true
k6 run --summary-export "$summary" "$here/scenarios/$scenario.js"
status=$?
ended="$(date -u +%Y-%m-%dT%H:%M:%SZ)"

# Metadata the report needs (RPS per step, run window for PromQL). Built with
# node so values are JSON-escaped; TOKEN/TOKENS_FILE contents never go in.
SCENARIO="$scenario" STARTED="$started" ENDED="$ended" EXIT_STATUS="$status" \
GIT_SHA="$(git -C "$here" rev-parse --short HEAD 2>/dev/null || echo unknown)" \
node -e '
  const e = process.env;
  const num = (v, d) => (v === undefined || v === "" ? d : Number(v));
  const meta = {
    scenario: e.SCENARIO + (e.SCENARIO === "health" && e.HEALTH_DB === "1" ? "+db" : ""),
    label: e.LABEL || null,
    base_url: e.BASE_URL,
    profile: e.PROFILE || "vus",
    levels: (e.LEVELS || "5,10,20,40").split(",").map(Number),
    step_s: num(e.STEP_S, 60),
    gap_s: num(e.GAP_S, 5),
    think_s: num(e.THINK_S, 1),
    p95_ms: num(e.P95_MS, 500),
    p99_ms: num(e.P99_MS, 0),
    error_rate: num(e.ERROR_RATE, 0.01),
    started_at: e.STARTED,
    ended_at: e.ENDED,
    k6_exit_status: Number(e.EXIT_STATUS),
    git_sha: e.GIT_SHA,
    command: ["BASE_URL", "PROFILE", "LEVELS", "STEP_S", "GAP_S", "THINK_S", "P95_MS", "P99_MS", "ERROR_RATE", "HEALTH_DB"]
      .filter((k) => e[k] !== undefined && e[k] !== "")
      .map((k) => `${k}=${e[k]}`)
      .concat([`loadtest/run.sh ${e.SCENARIO}`])
      .join(" "),
  };
  require("fs").writeFileSync(process.argv[1], JSON.stringify(meta, null, 2) + "\n");
' "$out/summary.meta.json"

if [[ -s "$summary" ]]; then
  node "$here/results/report.mjs" "$summary"
else
  echo "[loadtest] k6 produced no summary (exit $status) — nothing to report" >&2
fi
exit "$status"
