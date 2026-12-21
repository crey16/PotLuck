#!/bin/zsh
# Profile `root-ev` on the fixed benchmark input (issue #4). No sudo needed.
#
#   ./solver/benches/profile.sh                 # default rayon pool
#   RAYON_NUM_THREADS=1 ./solver/benches/profile.sh   # cleaner stacks, one thread
#
# Produces, in solver/benches/profiles/ (only *.svg is tracked — see the
# .gitignore there; the raw profiles are tens of MB):
#   root-ev.<T>t.sample.txt   macOS `sample` call tree (built in, no root)
#   root-ev.<T>t.folded       collapsed stacks          (benches/hotspots.mjs)
#   root-ev.<T>t.svg          flamegraph                (needs inferno)
#   root-ev.<T>t.samply.json.gz  Firefox-profiler file  (needs samply; open
#                             with `samply load <file>`)
#
# Tools:  cargo install inferno samply rustfilt   (user-level, no dtrace/sudo)
# `cargo flamegraph` needs dtrace and therefore sudo on macOS — not used.
#
# The profiling binary is a SEPARATE build in target/profiling with line-table
# debug info, so the release binaries the batch uses are untouched. Debug info
# does not change codegen. Under `lto = true` small helpers inline into their
# callers, so e.g. the showdown loop shows up as `evaluate_internal` self time.
set -eu
cd "$(dirname "$0")/.."            # -> solver/
export PATH="$HOME/.cargo/bin:$PATH"
FLOP=Qc9c4d
FIXTURE=benches/fixtures/bench-3bp.json
T="${RAYON_NUM_THREADS:-$(sysctl -n hw.ncpu)}"
OUTDIR=benches/profiles
mkdir -p "$OUTDIR"
TMP=$(mktemp -d "${TMPDIR:-/tmp}/potluck-prof.XXXXXX")
trap 'rm -rf "$TMP"' EXIT

CARGO_PROFILE_RELEASE_DEBUG=line-tables-only CARGO_TARGET_DIR=target/profiling \
  cargo build --release --quiet --bin root-ev
BIN=target/profiling/release/root-ev
export RAYON_NUM_THREADS="$T"

# 1. macOS `sample`: attach to the running solve for most of its life.
"$BIN" "$FLOP" "$TMP/ev" "$FIXTURE" 2> "$TMP/run.log" &
PID=$!
sleep 0.5
# Sample until the process exits (or 600s), 1ms interval.
sample "$PID" 600 1 -mayDie -file "$OUTDIR/root-ev.${T}t.sample.txt" >/dev/null 2>&1 || true
wait "$PID"
grep -v '^iteration' "$TMP/run.log"
echo "profile: wrote $OUTDIR/root-ev.${T}t.sample.txt"

# Hotspot table + collapsed stacks straight from the `sample` report.
# (NOT inferno-collapse-sample: on these deep rayon stacks it kept only ~8% of
# the samples, so its flamegraph proportions were wrong.)
node benches/hotspots.mjs "$OUTDIR/root-ev.${T}t.sample.txt" 20 --folded "$OUTDIR/root-ev.${T}t.folded"
if command -v inferno-flamegraph >/dev/null; then
  inferno-flamegraph --title "root-ev bench-3bp $FLOP, RAYON_NUM_THREADS=$T (busy samples; rayon frames elided)" \
    "$OUTDIR/root-ev.${T}t.folded" > "$OUTDIR/root-ev.${T}t.svg"
  echo "profile: wrote $OUTDIR/root-ev.${T}t.svg"
else
  echo "profile: inferno not installed — skip SVG (cargo install inferno)"
fi

# 2. samply (optional): a second run, recorded, for interactive inspection.
if command -v samply >/dev/null; then
  samply record --save-only --unstable-presymbolicate -o "$OUTDIR/root-ev.${T}t.samply.json.gz" \
    -- "$BIN" "$FLOP" "$TMP/ev2" "$FIXTURE" 2>/dev/null >/dev/null || echo "profile: samply failed"
  [[ -f "$OUTDIR/root-ev.${T}t.samply.json.gz" ]] && echo "profile: wrote $OUTDIR/root-ev.${T}t.samply.json.gz  (samply load it)"
fi
