#!/bin/zsh
# Solve root EVs for EVERY postflop subgame of the pruned 6-max preflop tree.
#
#   ./run-subgames.sh <subgame-dir> <out-root> [flops-file]
#
# ALWAYS LAUNCH DETACHED:
#   nohup ./run-subgames.sh subgames ev-all > batch.log 2>&1 &  disown
#
# 60 subgames x 25 flops x ~343s (100% ranges) = ~143 hours. A batch of that
# length cannot survive being a child of an interactive or tool-managed shell;
# it has been silently truncated twice already. See docs/14-m87a-solver-scope.md.
#
# COMPLETION IS A COUNT, NOT AN EXIT STATUS:
#   ls ev-all/*/*.ev.json | wc -l   against   60 * $(wc -l < flops.txt)
#
# Resumable: an existing <out-root>/<spot>/<flop>.ev.json is skipped, so the
# batch can be stopped and restarted without losing work. That matters at this
# length — a non-resumable multi-day job is one power cut from starting over.
#
# Memory peaks around 11.2 GB per solve, so these run SEQUENTIALLY on purpose.
# Two concurrent solves would swap on a 16 GB machine and finish slower than
# one at a time.
#
# ORDER MATTERS. `subgames/*.json` sorts l1 before l2 before l3, so the fifteen
# level-1 subgames — every position pair in a single-raised pot — complete
# first.
#
# WHAT THIS BATCH BUYS, precisely: `root-ev` exports per-hand ROOT EVs, which
# are the terminal payoffs the preflop solve needs. It does NOT export the
# scripted hand instances `/play` deals from — that is `main.rs`, a different
# binary. So completing these unlocks PREFLOP coverage at more seats, not
# full-hand play at more seats. Hero position on the setup screen stays gated
# on M10E's postflop packs regardless of how far this gets.
#
# A partial batch is still useful rather than merely incomplete — but only if
# you read COMPLETE subgames. The partial-batch rule in docs/14 applies per
# subgame: one averaged over 18 of 25 flops moved BB by 4.8 points against its
# own complete self, which is the same order as a whole iteration.
#
# RATE: measured ~900s/flop on this machine, not the 343s docs/14 quotes. That
# is ~15 days per complete pass. Run ./batch-status.sh for the live number.
#
# FLOP LISTS DO NOT MIX. flops.txt became the stratified set on 2026-08-08
# (M8.7F); ev-all/ holds 51 flops solved against the hand-picked list it
# replaced, preserved as flops/legacy-25.txt. Resuming into ev-all with the
# new default list would interleave two samples in one directory and the
# average would be over neither — so an out-root already holding boards the
# current list does not ask for is refused, not resumed. A stratified run
# gets a fresh out-root; the legacy batch resumes only with its own list
# passed explicitly.
#
# DONE MEANS VALID, NOT PRESENT. root-ev writes its .ev.json directly, so a
# kill mid-write used to leave a truncated file that the skip check below
# counted as complete forever. Two defences: each solve writes into a hidden
# scratch dir beside its final path and is renamed into place only after the
# solver exits 0 AND the file validates; and the skip check validates an
# existing file (parses as JSON, carries this flop and this subgame's pot and
# stack, two players) instead of trusting its existence. A file that fails is
# moved aside as <flop>.ev.json.corrupt-<timestamp> and re-solved. The rename
# is within one directory, so it is atomic, and nothing but a complete,
# validated file ever matches the *.ev.json glob that completion is counted by.
#
# ROOT_EV overrides the solver binary (a stub, for testing this script without
# an 11 GB solve). Default is the release build, as it always was.
set -e
cd "$(dirname "$0")"
SUBGAMES="${1:-subgames}"
OUTROOT="${2:-ev-all}"
FLOPS="${3:-flops.txt}"
ROOT_EV="${ROOT_EV:-./target/release/root-ev}"

# valid_ev <file> <flop> <cfg> — exit 0 iff <file> is a complete root-ev
# output for this flop and this subgame. python3 is what publish.sh already
# relies on for JSON.
valid_ev() {
  [[ -s "$1" ]] || return 1
  python3 -c '
import json, sys
path, flop, cfg = sys.argv[1:4]
try:
    with open(path) as f:
        d = json.load(f)
    with open(cfg) as f:
        c = json.load(f)
    ok = (d.get("flop") == flop and d.get("pot") == c["pot"]
          and d.get("stack") == c["stack"]
          and isinstance(d.get("players"), list) and len(d["players"]) == 2)
except Exception:
    ok = False
sys.exit(0 if ok else 1)
' "$1" "$2" "$3"
}

cargo build --release 2>/dev/null
mkdir -p "$OUTROOT"

STRAYS=$(comm -13 \
  <(tr -d ' \r' < "$FLOPS" | grep -v '^$' | sort -u) \
  <(ls "$OUTROOT"/*/*.ev.json 2>/dev/null | xargs -n1 basename 2>/dev/null | sed 's/\.ev\.json$//' | sort -u))
if [[ -n "$STRAYS" ]]; then
  echo "run-subgames: $OUTROOT already holds boards that are not on $FLOPS:"
  echo "$STRAYS" | head -5 | sed 's/^/  /'
  echo "It was solved against a different flop list. Use a fresh out-root, or"
  echo "pass the list it was started with (the legacy batch: flops/legacy-25.txt)."
  exit 1
fi

total=$(ls "$SUBGAMES"/*.json | wc -l | tr -d ' ')
n=0
for cfg in "$SUBGAMES"/*.json; do
  spot="${cfg:t:r}"
  n=$((n + 1))
  mkdir -p "$OUTROOT/$spot"
  echo "=== [$n/$total] $spot === $(date -u +%FT%TZ)"
  while read -r flop; do
    [[ -z "$flop" ]] && continue
    final="$OUTROOT/$spot/$flop.ev.json"
    if [[ -e "$final" ]]; then
      if valid_ev "$final" "$flop" "$cfg"; then
        continue
      fi
      aside="$final.corrupt-$(date -u +%Y%m%dT%H%M%SZ)"
      mv "$final" "$aside"
      echo "[$spot/$flop] existing output failed validation (truncated or wrong board) — moved to $aside, re-solving"
    fi
    # The solver's status is checked DIRECTLY rather than through a pipe. It
    # used to be `root-ev ... | grep -v "^iteration"`, and without pipefail the
    # loop's status is grep's: a flop whose output happened to be nothing but
    # iteration lines would make grep exit 1 and `set -e` would kill the whole
    # batch after that flop. Over a multi-day run that is a silent truncation,
    # and it is indistinguishable from a batch that has not started — this is
    # the exact bug already fixed in run-ev.sh.
    #
    # The status is captured with `|| rc=$?`, not `if ! ...; then status=$?`:
    # `status` is read-only in zsh (the script died on the assignment before
    # it could report), and inside `if ! cmd` $? is the NEGATED status, 0.
    partial="$OUTROOT/$spot/.partial-$flop"
    rm -rf "$partial"
    rc=0
    "$ROOT_EV" "$flop" "$partial" "$cfg" \
        > "$OUTROOT/$spot/$flop.run.log" 2>&1 || rc=$?
    if (( rc != 0 )); then
      rm -rf "$partial"
      echo "[$spot/$flop] SOLVER FAILED (exit $rc) — see $OUTROOT/$spot/$flop.run.log"
      exit "$rc"
    fi
    if ! valid_ev "$partial/$flop.ev.json" "$flop" "$cfg"; then
      echo "[$spot/$flop] SOLVER FAILED (exit 0 but output missing or invalid; left in $partial) — see $OUTROOT/$spot/$flop.run.log"
      exit 1
    fi
    mv "$partial/$flop.ev.json" "$final"
    rmdir "$partial" 2>/dev/null || true
    grep -v "^iteration" "$OUTROOT/$spot/$flop.run.log" || true
  done < "$FLOPS"
  echo "=== [$n/$total] $spot complete === $(date -u +%FT%TZ)"
done
echo "run-subgames: all $total subgames complete"
