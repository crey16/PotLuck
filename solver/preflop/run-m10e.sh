#!/bin/zsh
# The M10E blind-battle loop, detached (#9).
#
#   nohup caffeinate -i ./solver/preflop/run-m10e.sh >> solver/out-m10e/run.log 2>&1 & disown
#
# Pass 1 is the existing M8.7F solve (solver/ev-strat/, 100% vs 100%). Each
# later pass re-solves the two blind-battle subgames (p50 single-raised pot,
# p150 3-bet pot) with the ranges the previous pass's preflop strategy sends
# there, then `m10e.ts step` measures convergence and either stops (exit 10)
# or prepares the next pass (exit 0).
#
# BUDGET. MAX_PASS=4 (the original budget; passes 5-6 ran with 6) means at most three re-solve passes (2, 3, 4): ~2h each
# on this machine (p50 ~200s/flop, p150 ~75s/flop, 25 flops), inside the 3-6h
# the owner approved. If pass MAX_PASS is not converged the script stops and
# says so; it never runs past the budget.
#
# MACHINE SHARING. Another agent runs the coach LLM engine (`build/engine
# serve`) for evals. Before each pass the script waits while it is running,
# re-checking every 5 minutes, for at most 90 minutes, then goes ahead and
# logs that it did.
#
# Resumable: run-subgames.sh skips any flop whose validated .ev.json exists,
# and `step` is deterministic, so re-launching after a kill redoes only what
# is missing. COMPLETION IS A COUNT: 25 .ev.json per subgame per pass.
set -eu
cd "$(dirname "$0")/.."          # solver/
OUT=out-m10e
MAX_PASS="${MAX_PASS:-4}"
TSX=../node_modules/.bin/tsx
mkdir -p "$OUT"

wait_for_engine() {
  local waited=0
  while pgrep -f 'build/engine serve' > /dev/null; do
    if (( waited >= 90 )); then
      echo "run-m10e: engine still running after 90 min — launching anyway $(date -u +%FT%TZ)"
      return
    fi
    echo "run-m10e: coach engine running, waiting ($waited min) $(date -u +%FT%TZ)"
    sleep 300
    waited=$((waited + 5))
  done
}

# POWER. A pass is ~2h at full load: on battery it would drain the laptop, and
# closing the lid sleeps the Mac even under caffeinate.
wait_for_power() {
  until pmset -g batt | grep -q "'AC Power'"; do
    echo "run-m10e: on battery, waiting for AC power $(date -u +%FT%TZ)"
    sleep 60
  done
}

k=1
while true; do
  echo "=== run-m10e: step pass $k === $(date -u +%FT%TZ)"
  rc=0
  "$TSX" preflop/m10e.ts step --pass "$k" > "$OUT/step-$k.log" 2>&1 || rc=$?
  tail -3 "$OUT/step-$k.log"
  if (( rc == 10 )); then
    echo "run-m10e: CONVERGED at pass $k $(date -u +%FT%TZ)"
    exit 0
  elif (( rc != 0 )); then
    echo "run-m10e: step $k FAILED (exit $rc) — see $OUT/step-$k.log"
    exit "$rc"
  fi
  next=$((k + 1))
  if (( next > MAX_PASS )); then
    echo "run-m10e: BUDGET EXHAUSTED — pass $k not converged and MAX_PASS=$MAX_PASS $(date -u +%FT%TZ)"
    exit 3
  fi
  wait_for_engine
  wait_for_power
  echo "=== run-m10e: solving pass $next === $(date -u +%FT%TZ)"
  ./run-subgames.sh "$OUT/pass-$next/subgames" "$OUT/pass-$next/ev" flops.txt
  k=$next
done
