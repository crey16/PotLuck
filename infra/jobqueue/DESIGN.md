# Solver job queue — design (issue #3)

Status: **proposal, awaiting Collin's review.** The backend choice is
deliberately left open (§6). Everything under `infra/jobqueue/` other than this
doc, `README.md` and `REVIEW_HINTS.md` is scaffolding: real types and
protocols, `TODO(human)` bodies, and failing tests that define the behaviour.
The implementation is human-written (issue label `human-written`).

---

## 1. The compute unit

**One job = one `root-ev` solve of one (subgame, flop) pair.** That is exactly
the inner loop of `solver/run-subgames.sh` (lines 73–97), and it is the
smallest unit that produces a complete, independently-checkable output file.

```
root-ev <flop> <out_dir> <ranges.json>      # solver/src/bin/root-ev.rs
  in : subgame config (oop, ip, pot, stack)  e.g. solver/subgames-m87f/l1-sb-bb-p50-s975.json
  out: <out_dir>/<flop>.ev.json              {flop, pot, stack, exploitability, players[2]{hands, ev, weight}}
  log: "[AcQcTd] solved: exploitability 0.137 (0.27% pot) in 145s" on stderr
  exit: 0 ok · 2 usage · 101 any panic (every error path is an .expect())
```

Workers treat the binary as a black box. This issue never edits `solver/src`.

### Measured, not estimated

**The M8.7F batch** (`solver/run-m87f.sh`, log `solver/batch-m87f.log`,
outputs `solver/ev-strat/`): 4 subgames × 25 stratified flops
(`solver/flops.txt`) = **100 jobs, 100 solved, 0 failures.**

| Subgame | Jobs | min | median | max | Σ solve |
|---|---|---|---|---|---|
| `l1-sb-bb-p50-s975` (72% of postflop traffic) | 25 | 70s | 169s | 347s | 4,935s |
| `l2-sb-bb-p150-s925` (23%) | 25 | 30s | 63s | 121s | 1,816s |
| `l1-sb-btn-p60-s975` | 25 | 51s | 133s | 226s | 3,666s |
| `l1-hj-co-p65-s975` | 25 | 56s | 120s | 197s | 3,323s |
| **all** | **100** | **30s** | **129s** | **347s** | **13,740s** |

- Wall clock 2026-08-29T23:00:25Z → 2026-08-30T02:49:43Z ≈ **13,758s**, so
  everything that is not the solver cost ~18s across 100 jobs. **Queue
  throughput is irrelevant; correctness is the whole problem.**
- Each output is 55.5–55.9 KB (1,176 hands per player — every combo, because
  the ranges are 100%). Exploitability is 0.26–0.30% of pot against a 0.3%
  target with a 1,000-iteration cap (`root-ev.rs:66`); the worst of the 100 is
  0.29992%, i.e. every one met the target, one only just. `ev-strat/` totals 5.9 MB including run logs.

**The retired legacy batch** (`run-subgames.sh subgames ev-all`): 60 subgames ×
25 flops = **1,500 jobs**; stopped at 51. Observed mean 877s/flop (recent
~913s) against docs/14's 343s reference → **~15 days per pass**, ~two months to
convergence. `batch-status.sh`'s own comments explain why the mean misled: the
same flops took ~250s idle and 1,100–2,300s with `npm test` running.

**Resource envelope** (docs/14): a 100%-vs-100% solve peaks at **11.2 GB RSS**
and saturates **~10 cores**. One solve per 16 GB machine. Parallelism comes
from more machines/pods, never more threads per worker.

---

## 2. Why the current shell batch is fragile

Each item is in the code or the logs today.

1. **A partial output is indistinguishable from a finished one.** `root-ev`
   writes the final path directly — `File::create(&path)` then `write_all`
   (`root-ev.rs:103-104`), no temp file, no fsync — and `run-subgames.sh:80`
   treats `[[ -f "$OUTROOT/$spot/$flop.ev.json" ]]` as "done". A kill, OOM or
   power loss mid-write leaves a truncated file that every later run skips
   forever, and that the documented completion check (`ls …/*.ev.json | wc -l`)
   **counts**. "Completion is a count" is right; it is currently a count of
   *files*, not of *valid outputs*.
2. **One failure stops everything, and the failure path is itself broken.**
   `run-subgames.sh:90-94` exits the whole batch on the first non-zero solve —
   no retry, no skip. Worse, that branch does `status=$?`, and in zsh `status`
   is a read-only special parameter: the script dies with
   `read-only variable: status` (exit 1) before printing `SOLVER FAILED` or
   the solver's real exit code. (Reproduced in isolation; it never fired
   during M8.7F because nothing failed. Not fixed here — outside this issue's
   owned paths.)
3. **It has already been silently truncated, repeatedly.** The
   grep-under-`set -e` pipe bug killed batches twice (docs/14; comment at
   `run-subgames.sh:81-89`), and a battery sleep ate a pass (hence the
   `caffeinate -i` rule in `run-m87f.sh:21`). Each time it "looked exactly like
   a batch that had not started" (`batch-status.sh:12`).
4. **No mutual exclusion.** `batch-m87f.log` opens with a launch at
   22:59:28Z that logged a header and nothing else, then the real launch 57s
   later. Nothing stops two copies running at once; both would solve the same
   flop and race on the same output file.
5. **Liveness and progress are invisible.** Detached `nohup … & disown`
   reparents to init; the log and outputs are git-ignored. `batch-status.sh`
   needs `proc.sh` because `pgrep -f` was wrong, and it is hard-wired to the
   legacy batch (`ev-all/`, `flops/legacy-25.txt`, lines 26–29) — there is no
   status command for the M8.7F batch at all.
6. **No provenance.** An output records flop/pot/stack but not the solver
   commit, the config hash, or its own checksum. Rebuilding `root-ev` with a
   different iteration cap or target would mix silently into the same
   directory. Only *flop-list* mixing is guarded (the `STRAYS` check,
   `run-subgames.sh:60-71`), and on a fresh out-root that check works by
   accident: zsh's `nomatch` aborts the `ls` inside the process substitution,
   printing `no matches found: ev-strat/*/*.ev.json` (twice in
   `batch-m87f.log`) and yielding an empty list.
7. **Priority is encoded in filenames and directory duplication.** Level
   ordering relies on `l1` sorting before `l2`; the M8.7F priority pair is a
   second directory plus a second pass that re-walks it "at no cost".
8. **Single machine, sequential by necessity.** The 11.2 GB peak forbids
   concurrency on one box, and there is no way to spread one batch across two.

---

## 3. Requirements

| # | Requirement | Where it is pinned |
|---|---|---|
| R1 | **Sharding:** jobs are independent (subgame, flop) units; any number of workers on any number of hosts | `plan.py`, `test_jobqueue_plan.py` |
| R2 | **At-least-once delivery** from the queue; **idempotent outputs** so results are effectively-once | queue + result-store tests |
| R3 | **Idempotent submission:** enqueueing the same key twice yields one job, in any state | `test_duplicate_submit…`, `test_resubmitting_a_done_job…` |
| R4 | **Visibility timeout / lease** with heartbeat extension and a fencing token | `test_claimed_job_is_invisible…`, `test_heartbeat…`, `test_stale_lease…` |
| R5 | **Retries with exponential backoff + jitter**, bounded by `max_attempts` | `test_retry_policy…`, `test_nack_retries…` |
| R6 | **Poison-job handling:** lease expiry consumes an attempt (an OOM-killed worker never nacks); exhausted jobs go to a dead-letter set a human can redrive | `test_repeated_lease_expiry…`, `test_redrive…` |
| R7 | **Resumable progress lives in the result store**, so losing the queue loses nothing | `test_progress_survives_losing_the_queue` |
| R8 | **Complete = count of VALID outputs**, never an exit status and never the queue's DONE count | `test_exit_zero_with_bad_output…`, `test_count_valid…` |
| R9 | **Result integrity:** validated on write *and* on read; sha256 recorded; atomic write | `test_put_…`, `test_file_corrupted_after_put…`, `test_partial_file…` |
| R10 | **Output layout unchanged:** `<root>/<spot>/<flop>.ev.json`, so `accuracy.ts` / `evtable.ts` keep working | `test_put_stores_the_exact_bytes…` |
| R11 | **Priority = enqueue order** (the 95%-traffic subgames complete first, because docs/14's partial-batch rule makes only COMPLETE subgames readable) | `test_claim_order_is_enqueue_order` |
| R12 | Observable: counts by state, rates, durations (§9) | `QueueStats`; metrics are future work (#10) |

Non-goals: changing the solver; scheduling across heterogeneous memory sizes;
exactly-once *delivery* (not achievable, and not needed given R2).

---

## 4. Idempotency key

```
key = sha256( canonical_json(subgame_config) ‖ flop ‖ solver_version )
```

- **canonical_json** = sorted keys, fixed separators, UTF-8. Key order and
  whitespace in the config file must not change the key
  (`test_key_ignores_config_key_order`).
- The config includes `spot`, so two position labels on the same (pot, stack)
  game are *different* keys even though docs/16 notes they are the same game.
  That is deliberate: the key identifies the requested output, not the
  mathematical game. Collapsing them is a planning decision (already made in
  `run-m87f.sh`), not a queue one.
- **solver_version is mandatory.** Proposal: a hash over the git object ids of
  `HEAD:solver/src`, `HEAD:solver/Cargo.toml` and `HEAD:solver/Cargo.lock`
  (which pins `postflop-solver`) — *not* `HEAD:solver`, whose tree also covers
  the TypeScript analysis scripts and would mint a new version on every
  unrelated edit — plus `-dirty` if `git status --porcelain solver/src
  solver/Cargo.*` is non-empty; refuse to enqueue dirty in production. A hash
  of the built binary is the stricter alternative (open question 3).

The key is the queue's dedupe key (R3) **and** is written into the output's
sidecar `<flop>.ev.meta.json` together with the sha256 of the bytes. On read,
an output counts only if its bytes still match the recorded sha256 *and* its
recorded key matches the job's key — so an output from a different solver
build never satisfies the current plan (`test_output_from_another_solver_version_does_not_count`).

---

## 5. Job lifecycle

States: `PENDING` (possibly with `not_before` in the future = *scheduled*),
`LEASED`, `DONE`, `DEAD`. `attempts` counts **claims**.

```mermaid
stateDiagram-v2
    [*] --> PENDING: enqueue (new key)
    PENDING --> PENDING: enqueue (same key) — no-op
    PENDING --> LEASED: claim (not_before <= now)\nattempts += 1, new fencing token
    LEASED --> LEASED: heartbeat (token ok, unexpired)\nexpires_at = now + visibility
    LEASED --> DONE: ack (result durable + valid)
    LEASED --> PENDING: nack, attempts < max\nnot_before = now + backoff(attempts)
    LEASED --> DEAD: nack, attempts >= max
    LEASED --> LEASED: lease expired, attempts < max\nre-claimed by another worker
    LEASED --> DEAD: lease expired, attempts >= max\n(poison: OOM / hang every time)
    DEAD --> PENDING: redrive (human), attempts = 0
    DONE --> [*]
```

Worker loop:

```mermaid
flowchart TD
    A[claim] -->|none| Z[sleep with jitter] --> A
    A -->|lease| B{store.get(spec)\nvalid output exists?}
    B -->|yes| ACK[ack with existing record]
    B -->|no| C[fresh scratch dir\nstart heartbeat thread]
    C --> D[root-ev flop scratch/out cfg]
    D -->|exit != 0 / timeout| N[nack with log tail]
    D -->|exit 0| E[store.put: validate → tmp → fsync → rename → fsync dir → meta]
    E -->|InvalidOutput| N
    E -->|ok| ACK
    ACK -->|LeaseLost| L[drop it — output is already durable and idempotent]
    N --> F[stop heartbeat, delete scratch] --> A
    ACK --> F
    D -.->|SIGKILL / OOM| X[no ack, no nack:\nlease expires → retried, attempt consumed]
```

Ordering rule: **write durably, then ack.** Ack-then-write can lose a result;
write-then-ack can at worst redo one (which the store makes harmless).

Sizing defaults (all tunable, all placeholders until measured on the target
hardware): visibility timeout 120s with a 30s heartbeat — without heartbeats
the timeout would need to exceed the worst contended solve (2,300s observed),
which would make crash recovery take 40 minutes. `max_attempts` 5; backoff
30s × 2ⁿ capped at 15 min with ±20% jitter. A solve-level timeout of ~10× the
per-subgame median (e.g. 1,700s for `p50`) catches hangs that still heartbeat.

---

## 6. Backend options — **the choice is Collin's**

All three satisfy the `Queue` protocol in `queue.py`; the contract tests are
written against a `queue_factory` fixture so a second backend runs the same
suite. Scale is not a differentiator: ≤1,500 jobs, ≤ a few claims per minute.

### A. Postgres with `SELECT … FOR UPDATE SKIP LOCKED`

One `jobs` table (`key UNIQUE`, state, attempts, not_before, lease_expires_at,
leased_by, token, last_error, result jsonb). Claim is one transaction:
select the oldest claimable row `FOR UPDATE SKIP LOCKED LIMIT 1`, update it.

- ✅ Enqueue dedupe is a unique constraint (`ON CONFLICT (key) DO NOTHING`);
  the state machine, the dead-letter set and the stats are plain SQL; one
  authoritative clock (`now()` in the DB) removes cross-host clock skew.
- ✅ Durable, inspectable with `psql`, transactional ack + result record.
- ✅ The project already runs Postgres and already has the expand/constrain
  migration discipline (CLAUDE.md, 0009).
- ⚠️ **Not the production Supabase project:** the free tier auto-pauses after
  inactivity and the Postgres ports (5432/6543) are unreachable from the dev
  network while REST works (see the project memory notes). Run a small Postgres
  beside the workers instead (docker locally, a StatefulSet or managed instance
  for #7). This keeps solver infra out of the app's database and its RLS.
- ⚠️ Needs a connection per worker (trivial at this scale) and a migration story.

### B. Redis Streams + consumer groups

`XADD` jobs, `XREADGROUP` to claim, `XACK` to ack, `XAUTOCLAIM` with
`min-idle-time` for visibility timeout; the pending-entries list gives
delivery counts.

- ✅ Purpose-built at-least-once semantics; `XAUTOCLAIM` is a ready-made lease.
- ⚠️ No native delayed retry (needs a sorted set + mover), no native
  dead-letter (a second stream), and no dedupe — needs a `SET key NX` index
  that must stay consistent with the stream. More moving parts to get right
  than A for a smaller payoff.
- ⚠️ Durability depends on AOF configuration; a restart with RDB-only loses
  recent acks (harmless here because R7, but it surprises).

### C. A managed cloud queue (e.g. SQS standard + DLQ)

- ✅ Visibility timeout, `ChangeMessageVisibility` heartbeat, receive count and
  redrive-to-DLQ are native; nothing to operate.
- ⚠️ Dedupe only on FIFO queues and only within a 5-minute window — R3 still
  needs an external key store. Max visibility 12h. Stats are approximate.
- ⚠️ Adds a cloud account, credentials and cost to a project that otherwise
  runs on Vercel + Supabase; and the solver workers would have to run where
  they can reach it.

### Recommendation (not a decision)

**A, self-hosted Postgres**, with the in-memory backend kept as the
contract reference. It makes every requirement a constraint or a transaction
rather than a protocol between two data structures, and it is the easiest of
the three to inspect when a multi-day batch looks wrong — which is the failure
this project has actually had. Worth noting as a fourth, smaller option:
**SQLite (WAL) on the batch host** gives the same SQL model with zero
operations for the single-machine case, but cannot serve workers on other
hosts, so it does not get #7 anywhere.

---

## 7. Language: Python

- The repo already has a Python service (`api/`, FastAPI, pytest in `.venv`)
  and a `pyproject.toml` with `pythonpath = ["."]`, so `pytest infra/jobqueue`
  works with no new tooling.
- The worker is orchestration glue — subprocess, files, a DB client — which is
  Python's home ground; `psycopg`/`redis`/`boto3` are all first-class.
- Not TypeScript: the TS solver scripts are analysis tools run with `tsx`;
  nothing in the repo runs long-lived Node processes outside Next.js.
- Not Rust: the solver crate is off-limits to this issue, and a second crate
  buys speed in the one place it does not matter (§1: ~18s of overhead in 3.8h).

---

## 8. Kubernetes (issue #7)

- **Workers:** a `Deployment` (or an indexed `Job` per batch) of the worker
  image = `root-ev` release binary + Python worker. **One worker per pod, one
  pod per node-sized slot:** `requests: {memory: 12Gi, cpu: 10}`, `limits:
  {memory: 13Gi}`. An OOM kill is exactly the poison/crash path in §5; the pod
  restarts and the job is retried with an attempt consumed.
- **Graceful stop:** SIGTERM sets the `stop` event (`Worker.run_forever`).
  `terminationGracePeriodSeconds` cannot cover a 347s solve cheaply, so the
  contract is "abandon without acking" — the lease expires and the job retries.
  Never ack on SIGTERM.
- **Output storage:** a `ReadWriteMany` volume or object storage behind the
  `ResultStore` protocol. The atomic-rename guarantee holds on a local/POSIX
  filesystem; for object storage, write-then-verify by sha256 replaces rename
  (open question 5).
- **Enqueue** as a one-shot `Job` running `plan_jobs` + `enqueue_many`.
  Re-running it is safe by R3.
- **Autoscaling** on `pending + scheduled` (KEDA's Postgres/Redis scalers fit
  A/B). Scale to zero when the batch is done.

---

## 9. Metrics (feeds issue #10)

Prometheus names, proposed:

| Metric | Type | Labels | Why |
|---|---|---|---|
| `jobqueue_jobs` | gauge | `state` (pending/scheduled/leased/done/dead) | progress at a glance; `QueueStats` |
| `jobqueue_valid_outputs` | gauge | `subgame` | **the completion number** (R8), per subgame because only COMPLETE subgames are readable |
| `jobqueue_planned_jobs` | gauge | `subgame` | denominator for the above |
| `jobqueue_solve_seconds` | histogram | `subgame`, `outcome` | per-flop runtime; buckets around 30–2,400s |
| `jobqueue_attempts_total` | counter | `outcome` (ok/solver_error/invalid_output/timeout/lease_lost) | failure mix |
| `jobqueue_lease_expired_total` | counter | | crashes/OOMs; a spike means memory pressure |
| `jobqueue_dead_letter_total` | counter | | should be 0; page on >0 |
| `jobqueue_heartbeat_failures_total` | counter | | clock or DB trouble |
| `jobqueue_worker_busy` | gauge | `worker` | utilisation, for the 1/2/4/8-worker throughput measurement |
| `jobqueue_solver_peak_rss_bytes` | histogram | `subgame` | validates the 11.2 GB sizing per pot/stack |

Report the **median** solve time, not the mean — `batch-status.sh` already
learned that contention makes the mean measure the interference.

---

## 10. Open questions for Collin

1. **Backend:** A (Postgres SKIP LOCKED), B (Redis Streams), C (SQS), or SQLite
   for a single-host first cut? Recommendation above; your call.
2. **Throughput measurement (acceptance criterion 1/2/4/8 workers).** At
   11.2 GB per solve, 8 real workers needs ~100 GB across several machines.
   Options: measure on real hardware/pods; measure with narrowed ranges (much
   smaller, but no longer the production workload); or measure the queue alone
   with a sleep-based fake solver and report solver scaling separately. Which
   counts?
3. **What exactly is `solver_version`?** The git object ids of `solver/src` +
   `Cargo.{toml,lock}` (cheap,
   reproducible, but a local uncommitted change is invisible without the dirty
   check) or the sha256 of the built `root-ev` binary (exact, but changes
   with compiler/toolchain even when the maths does not)?
4. **Adopting the 100 existing `ev-strat/` outputs.** They have no meta
   sidecar, so under R9 they do not count. Write a one-off import that
   validates each and stamps it with the key of the binary that is *believed*
   to have produced it — or re-solve (~3.8h)? The import requires trusting
   that today's `solver/src` + `Cargo.lock` equal what ran on 2026-08-29.
5. **Output store:** keep the local filesystem layout (works with
   `accuracy.ts` unchanged) or move to object storage for #7 and sync down?
   Affects whether atomic rename is available.
6. **Output path vs. solver version.** The key includes the solver version but
   the path `<spot>/<flop>.ev.json` does not, so a new solver build would
   overwrite the old one's outputs in place. Mirror the existing "flop lists
   do not mix → fresh out-root" rule with "solver versions do not mix → one
   out-root per version"? (Recommended.)
7. **Exploitability gate.** `root-ev` stops at 1,000 iterations even if the
   0.3%-of-pot target was not reached, and still exits 0. Should validation
   reject `exploitability > pot × 0.003`? All 100 M8.7F outputs pass it; the
   tests do not pin it either way.
8. **Stale ack policy.** The contract rejects an ack from a superseded lease
   (`LeaseLost`) even when that worker's output is valid; the new holder will
   find the output and fast-ack. Alternative: accept a late ack if the result
   is valid. The tests pin the strict version; change them if you disagree.
9. **Should `nack` distinguish deterministic failures** (exit 2 usage error,
   invalid config → straight to DEAD) from transient ones (OOM, timeout →
   retry)? Currently every failure retries.
10. **Fix the two shell bugs found here** (`status` read-only in zsh at
    `run-subgames.sh:92`; the `nomatch` accident at `:62`) in a separate
    issue, or leave the shell batch frozen once the queue replaces it?
