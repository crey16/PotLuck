#!/usr/bin/env bash
# Queue equivalence for issue #4: is a solve run through the job queue, with
# several solves at once and fewer threads each, byte-identical to the same
# solve run alone?
#
#   ./solver/benches/queue-equivalence.sh                       # 2 workers x 6 threads
#   WORKERS=3 THREADS=4 ./solver/benches/queue-equivalence.sh
#   WORKERS=4 THREADS=3 ./solver/benches/queue-equivalence.sh
#
# Steps:
#   1. cargo build --release --locked
#   2. reference: target/release/root-ev run directly, one flop at a time, at
#      the default thread count, for every flop in fixtures/queue-flops.txt
#   3. a queue database: $JOBQUEUE_DSN if set (a fresh schema is used and
#      dropped), else a throwaway postgres:16-alpine container on a free
#      127.0.0.1 port, removed on exit
#   4. enqueue fixtures/ x queue-flops.txt under a unique solver version
#   5. work --workers $WORKERS --threads-per-worker $THREADS --solve-gb 1
#   6. cmp every queue output with its reference: ANY byte difference FAILS.
#      Flops are independent, so a difference would mean state leaking
#      between solves. There is deliberately no tolerance fallback here.
#   7. compare.mjs ties Qc9c4d back to the committed baseline (whose
#      SHA256SUMS is checked first)
#
# Needs: cargo, node, docker (unless JOBQUEUE_DSN is set) and a Python with
# psycopg: $PYTHON, else the repo's .venv, else python3. A system python3
# usually lacks psycopg, so outside the main checkout (e.g. a worktree with
# no .venv) run it as  PYTHON=/path/to/.venv/bin/python ./queue-equivalence.sh The fixture solves in
# ~10 s at 12 threads, so the whole run takes about 1-3 minutes. Correctness
# does not depend on machine load, so this needs no quiet window.
set -euo pipefail

SOLVER_DIR=$(cd "$(dirname "$0")/.." && pwd)
REPO=$(cd "$SOLVER_DIR/.." && pwd)
WORKERS=${WORKERS:-2}
THREADS=${THREADS:-6}
FIXTURES="$SOLVER_DIR/benches/fixtures"
FLOPS="$FIXTURES/queue-flops.txt"
BASE="$SOLVER_DIR/benches/baseline"
SPOT=bench-3bp

if [[ -n "${PYTHON:-}" ]]; then PY=$PYTHON
elif [[ -x "$REPO/.venv/bin/python" ]]; then PY="$REPO/.venv/bin/python"
else PY=python3; fi
"$PY" -c "import psycopg" 2>/dev/null || {
  echo "queue-equivalence: '$PY' cannot import psycopg, which the queue needs."
  echo "  Point PYTHON at a Python that has it, e.g.:"
  echo "    PYTHON=$REPO/.venv/bin/python $0"
  echo "  (or install it: $PY -m pip install 'psycopg[binary]>=3.2,<4')"
  exit 2
}

( cd "$BASE" && shasum -a 256 -c --quiet SHA256SUMS ) \
  || { echo "queue-equivalence: FAIL baseline files do not match benches/baseline/SHA256SUMS"; exit 1; }

WORK=$(mktemp -d "${TMPDIR:-/tmp}/potluck-queue-equiv.XXXXXX")
CONTAINER=""
SCHEMA="qeq_$(date +%s)_$$"
cleanup() {
  if [[ -n "$CONTAINER" ]]; then docker rm -f "$CONTAINER" >/dev/null 2>&1 || true
  elif [[ -n "${DSN:-}" ]]; then
    "$PY" -c "import psycopg,sys; c=psycopg.connect(sys.argv[1], autocommit=True); c.execute('DROP SCHEMA IF EXISTS \"%s\" CASCADE' % sys.argv[2])" \
      "$DSN" "$SCHEMA" >/dev/null 2>&1 || true
  fi
  rm -rf "$WORK"
}
trap cleanup EXIT

echo "queue-equivalence: ${WORKERS} workers x ${THREADS} threads; flops: $(tr '\n' ' ' < "$FLOPS")"
(cd "$SOLVER_DIR" && cargo build --release --locked --quiet)
BIN="$SOLVER_DIR/target/release/root-ev"

echo "-- reference: root-ev alone, default threads"
while read -r flop; do
  [[ -z "$flop" ]] && continue
  "$BIN" "$flop" "$WORK/ref" "$FIXTURES/$SPOT.json" 2> "$WORK/ref-$flop.log" || { cat "$WORK/ref-$flop.log"; exit 1; }
  grep -E 'solved' "$WORK/ref-$flop.log" | sed 's/^/   /'
done < "$FLOPS"

if [[ -n "${JOBQUEUE_DSN:-}" ]]; then
  DSN=$JOBQUEUE_DSN
  echo "-- queue database: \$JOBQUEUE_DSN, schema $SCHEMA"
else
  PORT=$("$PY" -c "import socket; s=socket.socket(); s.bind(('127.0.0.1',0)); print(s.getsockname()[1])")
  CONTAINER="potluck-queue-equiv-$$"
  docker run -d --rm --name "$CONTAINER" -e POSTGRES_PASSWORD=qeq -e POSTGRES_USER=qeq -e POSTGRES_DB=qeq \
    -p "127.0.0.1:$PORT:5432" postgres:16-alpine >/dev/null
  DSN="postgresql://qeq:qeq@127.0.0.1:$PORT/qeq"
  echo "-- queue database: throwaway container $CONTAINER on 127.0.0.1:$PORT"
  "$PY" - "$DSN" <<'PY'
import sys, time, psycopg
for _ in range(120):
    try:
        psycopg.connect(sys.argv[1], connect_timeout=2).close()
        sys.exit(0)
    except psycopg.OperationalError:
        time.sleep(0.5)
sys.exit("queue-equivalence: postgres did not come up")
PY
fi

cd "$REPO"
export JOBQUEUE_DSN=$DSN
"$PY" -m infra.jobqueue enqueue --schema "$SCHEMA" --subgames "$FIXTURES" --flops "$FLOPS" \
  --solver-version "equiv-$(date +%s)"
"$PY" -m infra.jobqueue work --schema "$SCHEMA" --workers "$WORKERS" --threads-per-worker "$THREADS" \
  --solve-gb 1 --until-drained --idle-sleep 0.5 --out "$WORK/q" --scratch "$WORK/scratch" \
  --binary "$BIN" 2> "$WORK/work.log" || { tail -40 "$WORK/work.log"; exit 1; }

echo "-- byte comparison: queue output vs reference"
fail=0
while read -r flop; do
  [[ -z "$flop" ]] && continue
  ref="$WORK/ref/$flop.ev.json"
  got="$WORK/q/$SPOT/$flop.ev.json"
  if [[ ! -f "$got" ]]; then echo "FAIL $flop: no queue output"; fail=1
  elif cmp -s "$ref" "$got"; then
    threads=$("$PY" -c "import json,sys; print(json.load(open(sys.argv[1]))['provenance'].get('threads'))" \
      "$WORK/q/$SPOT/$flop.ev.meta.json")
    echo "PASS $flop: BYTE-IDENTICAL (queue solve ran with RAYON_NUM_THREADS=$threads)"
  else echo "FAIL $flop: queue output differs from the reference"; fail=1; fi
done < "$FLOPS"
[[ $fail -eq 0 ]] || { echo "queue-equivalence: FAIL"; exit 1; }

node "$SOLVER_DIR/benches/compare.mjs" ev "$BASE/$SPOT.Qc9c4d.ev.json" "$WORK/q/$SPOT/Qc9c4d.ev.json"
echo "queue-equivalence: OK"
