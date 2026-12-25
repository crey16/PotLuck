# Solver job queue — design (issue #3)

Status: **implemented** (2026-12-23), built with AI coding agents. This doc
began as the proposal that shipped with the scaffolding (PR #31); the open
choices it listed are now decided, and §6 and §10 record each decision. For
a plain-English walk-through with the reasoning and the alternatives, read
[`EXPLAINER.md`](EXPLAINER.md) first.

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

> **Revisited by #4 (2026-12-25), and the measurement kept the default.**
> `work --workers auto` can run as many workers as RAM allows,
> `max(1, floor((RAM - 8 GiB) / 11.2 GiB))`, each with `cores / workers`
> threads through `RAYON_NUM_THREADS` (3 × 4 on the 48 GiB Mac). Measured,
> that was 6–12% *slower* than one solve with every core, so the default
> stays one worker per machine using all its cores. More machines still add
> capacity. See [`PARALLELISM.md`](PARALLELISM.md) and
> [`solver/PROFILING.md`](../../solver/PROFILING.md) §8.

---

## 2. Why the current shell batch is fragile

Each item was in the code or the logs when this was written (PR #31).
**Update:** `run-subgames.sh` has since been fixed on `main` (commit `1eae147`)
for items 1 and 2: it now solves into a scratch dir, validates, renames into
place, and captures the exit status without the zsh `status` trap. Items 3–8
still motivate the queue: the shell batch remains single-machine, sequential,
unguarded against a second copy, and without per-output provenance.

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
   *(Superseded by #4, 2026-12-25: the 11.2 GB peak limits concurrency on one
   box to what RAM allows, rather than forbidding it. See
   [`PARALLELISM.md`](PARALLELISM.md).)*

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
    LEASED --> PENDING: lease expired, attempts < max\nclaimable at once (no backoff)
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

An expired lease is settled lazily ("reaped") at the start of every queue
operation: it goes back to `PENDING` with `last_error = "lease expired: …"`,
or to `DEAD` if that claim was the last allowed. No background sweeper is
needed, and a job never sits in `LEASED` with a lease that has run out as far
as any reader can tell.

Ordering rule: **write durably, then ack.** Ack-then-write can lose a result;
write-then-ack can at worst redo one (which the store makes harmless).

Sizing defaults (all tunable via the CLI, all placeholders until measured on
the target hardware): visibility timeout 120s with a 30s heartbeat — without heartbeats
the timeout would need to exceed the worst contended solve (2,300s observed),
which would make crash recovery take 40 minutes. `max_attempts` 5; backoff
30s × 2ⁿ capped at 15 min with ±20% jitter. A solve-level timeout catches
hangs that still heartbeat; the CLI defaults it to **3,600s** for every
subgame — above the 2,300s worst contended solve — rather than ~10× each
subgame's median, because one flat ceiling is harder to get wrong and a hang is
rare enough that waiting an hour to notice costs little.

---

## 6. Backend options — **decided: A, self-hosted Postgres** (`postgres.py`)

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

### Decision

**A, self-hosted Postgres** (`PostgresQueue`), with the in-memory backend kept as the
contract reference. It makes every requirement a constraint or a transaction
rather than a protocol between two data structures, and it is the easiest of
the three to inspect when a multi-day batch looks wrong — which is the failure
this project has actually had. Worth noting as a fourth, smaller option:
**SQLite (WAL) on the batch host** gives the same SQL model with zero
operations for the single-machine case, but cannot serve workers on other
hosts, so it does not get #7 anywhere.

`tests/conftest.py` runs the whole contract suite, and every worker test,
against both `InMemoryQueue` and `PostgresQueue` (the latter when
`JOBQUEUE_TEST_DSN` names a throwaway database; CI provides one in
`.github/workflows/jobqueue.yml`). `psycopg` was already a dependency in
`api/requirements.txt`, so the backend adds no new package.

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

## 10. Decisions on the open questions

The scaffolding left these open. Each is now decided; EXPLAINER.md gives the
reasoning in plain English.

1. **Backend:** A, Postgres `SKIP LOCKED` (§6). In-memory stays as the
   contract reference.
2. **Throughput at 1/2/4/8 workers: still open.** The tests prove the queue
   distributes work correctly across processes with a stub solver; a real
   solver-scaling number needs ~12 GB per worker of real hardware, which this
   change did not have. Measure it on #7's pods.
   *(#4 builds the measurement: `python -m infra.jobqueue.benchmark` compares
   1×12, 2×6, 3×4 and 4×3 through the queue on one machine. Numbers will be in
   PROFILING.md §8 once a quiet-window run is committed.)*
3. **`solver_version`:** the git object ids of `solver/src` +
   `Cargo.{toml,lock}`, hashed to `solver@<16 hex>`, with `-dirty` appended
   when those paths have uncommitted changes; `enqueue` refuses a dirty
   version without `--allow-dirty` (`version.py`). The binary's own sha256 is
   **also** written to every output's meta sidecar as provenance, so a binary
   built from different source is detectable, without making the key
   change with the compiler.
4. **Adopting the 100 `ev-strat/` outputs: not done.** No import was written
   and `ev-strat/` was not touched. Under the rules here those files do not
   count (no meta sidecar). Re-solving them (~3.8h) is the clean option; an
   import would require trusting today's `solver/src` equals what ran in
   August.
5. **Output store:** the local/POSIX filesystem layout, unchanged, so
   `accuracy.ts`/`evtable.ts` work as before. Object storage is deferred to #7.
6. **Output path vs. solver version:** one out-root per solver version is the
   rule (documented in EXPLAINER.md). If an output from another version is
   found at the path being written, `put` **moves it aside**
   (`*.displaced-<time>`) instead of silently overwriting or deleting it.
7. **Exploitability gate: not enforced.** `root-ev` is deterministic enough
   that a solve that missed the 0.3% target will miss it again; rejecting it
   would burn every retry and dead-letter the job for no new information.
   The value stays in the output for `accuracy.ts` to judge.
8. **Stale ack policy: strict**, as the tests pin. A superseded lease cannot
   ack; its output is already durable and the new holder fast-acks it.
9. **Deterministic vs transient failures:** every failure retries, up to
   `max_attempts`. A usage error fails in milliseconds, so the waste is
   negligible, and misclassifying a transient failure as permanent would be
   worse. Revisit if a real batch shows otherwise.
10. **The shell-runner bugs** were fixed on `main` separately (`1eae147`);
    this change does not edit `run-subgames.sh`.
