#!/bin/zsh
# Equivalence check for issue #4: does the solver still produce the baseline
# output on the fixed benchmark input?
#
#   ./solver/benches/equivalence.sh              # default rayon pool
#   RAYON_NUM_THREADS=1 ./solver/benches/equivalence.sh
#   ./solver/benches/equivalence.sh --update     # REWRITE the baseline (see below)
#
# Runs BOTH production binaries, unmodified, on benches/fixtures/bench-3bp.json
# and flop Qc9c4d:
#   root-ev         -> root EVs, compared per hand within EV_TOL (compare.mjs)
#   potluck-solver  -> 50 scripted /play instances, seed 1, compared u8 +-1
# against the committed files in benches/baseline/. Tolerances and their
# reasons are in compare.mjs. ~10s per binary at 12 threads, ~75s at 1.
#
# --update exists for ONE legitimate case: the baseline itself is meant to
# change (a deliberate solver-behaviour change, not a speedup). A
# parallelisation must pass WITHOUT --update — that is the whole point.
set -eu
cd "$(dirname "$0")/.."            # -> solver/
FLOP=Qc9c4d
FIXTURE=benches/fixtures/bench-3bp.json
BASE=benches/baseline
N_INST=50
SEED=1

# The baseline is only evidence if it is the committed one: refuse to compare
# against a file that no longer matches benches/baseline/SHA256SUMS.
if [[ "${1:-}" != "--update" ]]; then
  ( cd "$BASE" && shasum -a 256 -c --quiet SHA256SUMS ) \
    || { echo "equivalence: FAIL baseline files do not match solver/$BASE/SHA256SUMS"; exit 1; }
fi

cargo build --release --quiet
OUT=$(mktemp -d "${TMPDIR:-/tmp}/potluck-equiv.XXXXXX")
trap 'rm -rf "$OUT"' EXIT

echo "equivalence: RAYON_NUM_THREADS=${RAYON_NUM_THREADS:-default}  fixture=$FIXTURE  flop=$FLOP"
./target/release/root-ev "$FLOP" "$OUT/ev" "$FIXTURE" 2> "$OUT/root-ev.log" || { cat "$OUT/root-ev.log"; exit 1; }
grep -v '^iteration' "$OUT/root-ev.log" | sed 's/^/  root-ev: /'
./target/release/potluck-solver "$FLOP" "$OUT/inst" "$FIXTURE" "$N_INST" "$SEED" 2> "$OUT/inst.log" || { cat "$OUT/inst.log"; exit 1; }
grep -E 'solved|wrote' "$OUT/inst.log" | sed 's/^/  potluck-solver: /'

if [[ "${1:-}" == "--update" ]]; then
  mkdir -p "$BASE"
  cp "$OUT/ev/$FLOP.ev.json" "$BASE/bench-3bp.$FLOP.ev.json"
  cp "$OUT/inst/$FLOP.json.gz" "$BASE/bench-3bp.$FLOP.instances.json.gz"
  shasum -a 256 "$BASE"/bench-3bp.* | sed "s#$BASE/##" > "$BASE/SHA256SUMS"
  echo "equivalence: baseline REWRITTEN in solver/$BASE — commit it deliberately."
  exit 0
fi

node benches/compare.mjs ev "$BASE/bench-3bp.$FLOP.ev.json" "$OUT/ev/$FLOP.ev.json"
node benches/compare.mjs instances "$BASE/bench-3bp.$FLOP.instances.json.gz" "$OUT/inst/$FLOP.json.gz"
echo "equivalence: OK"
