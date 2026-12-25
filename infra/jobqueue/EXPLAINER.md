# The solver job queue, explained

This is a plain-English guide to `infra/jobqueue/` (issue #3). It says what
the queue is for, how a piece of work moves through it, why each design
choice was made and what was rejected, what can go wrong, and how to run it.
`DESIGN.md` is the engineering spec. This guide is the version that assumes
no background.

**Who built it.** The queue was designed and implemented with AI coding
agents, in the same way as the rest of this repository. The owner did not
write it by hand.

---

## 1. The problem

The solver precomputes poker equilibria offline. The real unit of work is
**one solve**: run the `root-ev` program on one *subgame* (one betting
situation: who is in the hand, the pot and the stacks) for one *flop* (the
first three community cards). Each solve:

- takes **30 seconds to 6 minutes** on a quiet machine, and over 30 minutes
  on a busy one;
- uses about **11 GB of memory** and **~10 CPU cores**;
- writes one output file, `<subgame>/<flop>.ev.json`.

A batch is a few subgames times 25 flops (100 solves for M8.7F) and can grow
to 60 subgames (1,500 solves, about two weeks on one machine).

Until now, batches ran from shell scripts (`solver/run-subgames.sh`,
`run-m87f.sh`). Those scripts have hit real failures: half-written files
counted as finished, a single failure stopping the whole batch, a laptop
going to sleep and losing a pass, two copies running at once, and nothing
recording which build of the solver produced which file. Most importantly,
they can only use **one machine, one solve at a time**, because a second
11 GB solve does not fit beside the first.

The queue fixes this. The work is split into independent solves, any number
of *workers* on any number of machines take solves from a shared list, every
result is checked before it counts, and the batch survives crashes, kills
and restarts without losing or duplicating work.

> **Worker**: a program that repeatedly takes one job, runs the solver,
> stores the result, and asks for the next. You run as many as you have
> machines (or memory) for.

---

## 2. How one job flows

```mermaid
flowchart TD
    P["plan<br/>(subgame folders × flop list)"] -->|enqueue| Q[("queue<br/>Postgres table")]
    Q -->|"claim: lease for 120s"| W[worker]
    W -->|"already a valid output?"| S{{result store}}
    S -->|"yes: skip the solve"| ACK
    W -->|no| R["run root-ev<br/>in a private scratch folder"]
    R -->|"heartbeat every 30s<br/>keeps the lease alive"| Q
    R -->|"crashed / bad exit / timeout"| NACK["nack: retry later<br/>(or dead-letter)"]
    R -->|"exit 0 + file"| V{"validate the file"}
    V -->|invalid| NACK
    V -->|valid| WR["write atomically:<br/>temp file → rename<br/>then the .meta.json"]
    WR --> ACK["ack: job DONE"]
    NACK --> Q
    ACK --> Q
```

Step by step:

1. **Plan.** `enqueue` reads the subgame config folders (priority folder
   first) and the flop list, and builds one job per (subgame, flop).
2. **Enqueue.** Each job is added to the queue table unless an identical job
   is already there, whatever state it is in.
3. **Claim.** A worker asks for the oldest available job and receives a
   **lease**.
   > **Lease**: temporary ownership of a job with an expiry time (120 s by
   > default). While the lease is live no other worker can take the job. If
   > the worker vanishes, the lease runs out and the job becomes available
   > again. Nobody has to notice the crash.
4. **Skip if already done.** If the result folder already has a valid output
   for this exact job (for example, an earlier worker saved it and died
   before reporting back), the worker reports DONE without solving.
5. **Solve.** The worker runs `root-ev` in a private, empty scratch folder.
   While it runs, a background *heartbeat* renews the lease every 30 seconds,
   so a 30-minute solve keeps its job.
6. **Validate.** An exit code of 0 is not taken as proof of success. The
   output must parse as JSON, name the right flop, pot and stack, have two
   players with matching non-empty lists, and contain only real numbers.
7. **Store atomically.** The bytes go into a temporary file beside the final
   one, are flushed to disk, and are then *renamed* into place. A rename is
   all-or-nothing, so a half-written `.ev.json` never appears. A small
   `<flop>.ev.meta.json` is written next to it, recording which job produced
   the file and a fingerprint (sha256) of its exact bytes.
8. **Ack.** Only after the file is safely on disk does the worker tell the
   queue the job is DONE.
   > **Ack / nack**: "acknowledge" (done, here is the result) and "negative
   > acknowledge" (failed, here is why).

Each job moves through these states:

```mermaid
stateDiagram-v2
    [*] --> PENDING: enqueue
    PENDING --> LEASED: a worker claims it
    LEASED --> DONE: valid output stored, then ack
    LEASED --> PENDING: failure, retries left (wait, then retry)
    LEASED --> PENDING: lease ran out (worker died), retries left
    LEASED --> DEAD: failure or lease ran out on the last allowed try
    DEAD --> PENDING: a person runs "redrive" after fixing the cause
```

---

## 3. The design choices, and why

### 3.1 Where the job list lives: a small Postgres database

**Chosen:** one Postgres table, one row per job (`postgres.py`).

**Why:** every rule the queue needs becomes something the database already
enforces:
- "Never two copies of the same job": a `UNIQUE` column.
- "Never two workers on one job": row locking (next section).
- "What is the state of the batch?": one SQL query, readable by anyone with
  `psql` (the standard Postgres command-line client).

It is durable, it works across machines, and Postgres is already in use in
this project. The database also supplies the clock for lease expiry (3.3).

**Alternatives considered:**
- **Redis Streams** (an in-memory data store with a built-in work-queue
  feature). Leasing is built in, but delayed retries, dead letters and
  duplicate detection would each need an extra structure kept in sync by
  hand. That is more moving parts for a smaller payoff.
- **A cloud queue (AWS SQS).** Leasing and dead letters are built in, but
  duplicate detection only covers a 5-minute window, and it adds a cloud
  account, credentials and cost to a project that has none.
- **SQLite**, a database stored as a single file. It needs no setup, but only
  one machine can use it, which defeats the purpose of spreading work across
  machines.
- **The app's Supabase database.** Rejected outright. The free tier pauses
  itself when idle, its database ports are blocked on the dev network, and
  solver bookkeeping does not belong next to user data. The CLI refuses any
  connection string containing "supabase".

An **in-memory queue** (`InMemoryQueue`) is kept alongside as the reference
implementation. Every queue test runs against both, so the two cannot quietly
behave differently.

### 3.2 How two workers are kept off the same job: leasing, not locking

**Chosen:** time-limited leases with heartbeats. Claiming uses Postgres's
`SELECT … FOR UPDATE SKIP LOCKED`.
> **SKIP LOCKED**: "give me the oldest available row, and skip any row
> another worker is grabbing at this instant". Two workers asking at the same
> moment get different jobs, and neither waits on the other.

**Why:** a worker can die at any moment: out of memory, killed, or a laptop
lid closed. With a lease, recovery happens automatically when the lease runs
out. Every claim also gets a fresh random **fencing token**, a ticket number
that is valid for that claim only. If a slow worker's lease expires and
another worker takes the job, the slow worker's old ticket is refused, so it
cannot mark the job done or failed on the new owner's behalf.

**Alternatives considered:**
- **Hold a database lock for the whole solve.** A crashed worker's lock
  lingers until the connection times out, which can take a long time. It
  also ties up a database connection for up to an hour and gives no way to
  tell "slow" from "dead".
- **A long lease with no heartbeat.** The lease would have to outlast the
  slowest solve (over 30 minutes), so a crash would take 30+ minutes to
  notice. A 120 s lease renewed every 30 s notices within 2 minutes.

### 3.3 One clock

Each machine's clock can be off by a few seconds. If workers compared lease
times against their own clocks, two of them could both believe they hold the
same lease. In production, every lease decision uses the **database's**
clock, read inside the same transaction as the change. (The tests inject a
fake clock instead, so they can "advance time" instantly.)

### 3.4 Retries: capped, with growing waits, and crashes count

**Chosen:** a failed job waits 30 s, then 60 s, 120 s and so on (capped at
15 minutes), with ±20% randomness. After **5 tries** it becomes **DEAD**
(parked in a "dead letter" list for a person to look at). A lease that runs
out counts as a try, just like an explicit failure.

**Why:**
- *Growing waits* (exponential backoff) let a temporary problem, such as a
  full disk or a database blip, clear before the next attempt.
- *Randomness* (jitter) stops 50 jobs that failed together from all retrying
  in the same second.
- *Crashes count* because a job that always runs out of memory never reports
  failure; its worker just dies. Without counting expired leases, that job
  would crash workers forever.
- *A cap plus a dead-letter list* means one broken job cannot block the
  batch, and the failure reason (the last lines of the solver's log) is kept
  for whoever looks.

**Alternatives considered:** retrying forever (a poison job never stops);
stopping the batch on the first failure (what the old shell script did);
treating "usage" errors as instantly permanent (rejected for now: they fail
in milliseconds, so retrying them costs nothing, and calling a temporary
failure permanent would be worse).

### 3.5 Doing each job once in effect: idempotency at both ends

> **Idempotent**: doing it twice has the same effect as doing it once.

The queue promises **at-least-once** delivery: a job can occasionally run
twice (a slow worker and its replacement). That is unavoidable, so the design
makes running twice harmless instead of trying to prevent it:

- **Each job has an identity key**: a fingerprint (sha256) of the subgame
  config, the flop and the solver version. The config is written out in a
  fixed key order and spacing first, so reformatting a config file does not
  change the key. Enqueuing the same plan twice adds nothing, whether the
  first copy is pending, done or dead.
- **The result store keeps the first valid output.** If a second worker
  finishes the same job, the store sees a valid file is already there and
  keeps it. A per-file lock stops two writers from interleaving.

**Alternative considered:** exactly-once delivery. No queue can guarantee it
when workers can crash between "finished" and "reported". Chasing it adds
complexity and still fails.

### 3.6 "Done" means a valid file, not an exit code or the queue's count

This is the rule the shell runners already follow: **completion is a count
of valid outputs**. `status` re-reads every output file, checks its
fingerprint against the `.meta.json`, re-validates the contents, and reports
per subgame:

```
completion = VALID outputs in /data/ev-out against the plan (solver solver@3f2a…):
  l1-sb-bb-p50-s975              25/25 COMPLETE
  l2-sb-bb-p150-s925             24/25 partial: do not read (docs/14 partial-batch rule)
```

It reports per subgame because **only COMPLETE subgames may be read**. An
average over 24 of 25 flops is measurably wrong (docs/14). The queue's own
"done" count is a convenience. If a file is damaged after the fact, the queue
still says done while completion drops, and completion is the number to
trust.

An output from a different **solver version** never counts toward the
current plan, because its `.meta.json` names a different key.

### 3.7 What "solver version" means

`solver@<16 hex>`: a fingerprint of the committed contents of `solver/src`,
`solver/Cargo.toml` and `solver/Cargo.lock`, which together pin the solver
code and its `postflop-solver` dependency. If those files have uncommitted
edits, the version ends in `-dirty` and `enqueue` refuses to use it unless
told `--allow-dirty`, because nobody could rebuild that exact solver later.
Each output's `.meta.json` also records the fingerprint of the actual binary
that ran, so a binary built from different source can be spotted.

**Alternative considered:** using the binary's fingerprint as the version.
It is exact, but it changes whenever the compiler changes even if the maths
does not, which would invalidate finished batches for no reason.

### 3.8 How parallelism maps to cores and machines

**One worker runs one solve at a time. By default a machine runs one worker,
and that solve uses every core** (issue #4). The idea behind #4 was that
several smaller solves would keep the cores busier than one 12-thread solve.
Measured on 2026-12-25, they didn't: 2×6, 3×4 and 4×3 were 6–12% slower than
1×12 on the 12-core Mac (`solver/PROFILING.md` §8). `--workers auto` still
runs the most that fit in RAM, `max(1, floor((RAM - 8 GiB reserve) / 11.2 GiB))`,
with `cores / workers` threads each (3 × 4 on the 48 GiB Mac). Keep it for
workloads where concurrency has been measured to help. Asking for more
workers than RAM allows is an error, not a warning.

More machines still add capacity on top: each one runs its own worker
against the same queue, or one Kubernetes pod per solve
(#7 owns that deployment).

The thread count is never part of a job's identity, because the output is
byte-identical at any thread count. The solver's own code (`solver/src`) was
not modified. The full write-up, including the alternatives considered and
how it is measured, is in [`PARALLELISM.md`](PARALLELISM.md).

### 3.9 Language: Python

The repo already has a Python service and test setup. The worker is glue
(start a program, move files, talk to a database), which Python does well.
Queue overhead was measured at about 18 seconds across a 3.8-hour batch, so
raw speed does not matter here.

---

## 4. What can go wrong, and what happens

| Situation | What happens |
|---|---|
| Worker killed mid-solve (out of memory, `kill -9`, power loss) | No report is sent. The lease runs out within 2 minutes, the job goes back to pending with one try used, and another worker picks it up. |
| Solver exits with an error | The job is nacked with the last lines of the log and retried after a wait. |
| Solver exits 0 but the file is truncated or for the wrong board | Validation fails, so it is nacked and retried. Nothing reaches the result folder. |
| Solver hangs | It is killed after `--solve-timeout` (default 1 hour), then nacked. |
| Same job fails every time | After 5 tries it is DEAD. `status` lists it with the reason. Fix the cause, then `redrive`. |
| Two workers end up solving the same job | The first valid file is kept. The slow worker's report is refused because its ticket is stale. No duplicate, no damage. |
| Crash halfway through writing a file | The temp-then-rename write means the final file is either complete or absent. A crash between the file and its `.meta.json` reads as "not done", which is the safe direction. |
| A file is damaged later (bad copy, disk trouble) | Its fingerprint no longer matches, so it stops counting. The queue still lists that job as done and will not take it again, so run `enqueue` and `work` with a new `--schema` (a fresh job list). Workers skip every job that still has a valid file and re-solve only the damaged one. |
| An old or broken file sits where a new one must go | It is renamed aside (`…displaced-<time>`), never deleted. |
| The whole queue database is lost | Nothing is lost that matters. Progress lives in the result folder. Re-run `enqueue` into a new database and workers skip every job whose valid output already exists. |
| Database briefly unreachable | Workers log the error, wait, and retry. A heartbeat that cannot reach the database keeps trying until the lease would expire. |
| Two `enqueue` commands at once | The unique key means each job is still created exactly once. |
| Result folder on a network drive shared across machines | **Caveat.** The per-file lock and atomic rename are reliable on a local disk; some network filesystems weaken them. Prefer a local disk per machine, or wait for #7's storage decision. |

Not every failure is retried automatically. A DEAD job waits for a person,
on purpose.

The output folder also holds small hidden `.<flop>.lock` files, used for the
per-file lock. They are harmless, and no reader looks at them (readers only
pick up names ending in `.ev.json`).

---

## 5. How to run it

All commands run from the repo root. The queue needs its **own** Postgres.
For a local run, a throwaway container is enough:

```sh
docker run -d --name solver-queue-pg -e POSTGRES_PASSWORD=change-me \
    -e POSTGRES_USER=jq -e POSTGRES_DB=jq -p 127.0.0.1:55444:5432 postgres:16-alpine
export JOBQUEUE_DSN=postgresql://jq:change-me@127.0.0.1:55444/jq
```

Build the solver once (`cd solver && cargo build --release`), then:

```sh
# 1. Add the plan (priority folder first). Safe to repeat: it adds only what is missing.
.venv/bin/python -m infra.jobqueue enqueue \
    --subgames solver/subgames-m87f-priority solver/subgames-m87f --flops solver/flops.txt

# 2. Run a worker on this machine: 1 solve at a time using every core (it prints the decision).
#    Use a FRESH output folder per solver version (never solver/ev-strat or solver/ev).
caffeinate -i .venv/bin/python -m infra.jobqueue work \
    --binary solver/target/release/root-ev --out /data/ev-out-<version> --until-drained

# 3. Check progress at any time, from any machine.
.venv/bin/python -m infra.jobqueue status \
    --subgames solver/subgames-m87f-priority solver/subgames-m87f --flops solver/flops.txt \
    --out /data/ev-out-<version>

# 4. After fixing whatever killed a dead job:
.venv/bin/python -m infra.jobqueue redrive --all
```

More machines: run step 2 on each one, pointing at the same `JOBQUEUE_DSN`.
On a Mac, `caffeinate -i` stops sleep from pausing the batch. Ctrl-C stops
the workers. Any job in flight is abandoned and retried later (one try used).
On Kubernetes, `SIGTERM` makes a worker stop after its current job.

Useful options for `work`: `--workers N|auto` (default `1`, one solve using
every core, which measured fastest, see `solver/PROFILING.md` §8; `auto` is
the most RAM allows), `--threads-per-worker`, `--solve-gb`, `--reserve-gb` (see
[`PARALLELISM.md`](PARALLELISM.md) §6), `--visibility` (lease length, default 120 s),
`--heartbeat` (default 30 s; must be at most half the lease),
`--solve-timeout` (default 3600 s), `--max-attempts` (default 5).

Tests: `.venv/bin/python -m pytest infra/jobqueue -q`. Set `JOBQUEUE_TEST_DSN`
to a throwaway Postgres to include the Postgres half (see `README.md`). The
tests never run the real solver. They use `tests/stub_root_ev.py`, a
stand-in with the same command line that finishes instantly.

---

## 6. What it deliberately does not do

- **It does not change the solver.** `solver/src` is untouched. Speed inside
  one solve is the solver's business.
- **It does not deploy anything.** Kubernetes manifests belong to #7. Metrics
  and dashboards belong to #10; `DESIGN.md` §9 lists the proposed metrics.
- **It does not adopt the existing `solver/ev-strat/` outputs.** They have no
  `.meta.json`, so they do not count under these rules. Re-solving is the
  clean path (about 3.8 hours). This change never reads or writes that
  folder.
- **It does not reject solves that missed the accuracy target.** The solver
  stops after 1,000 iterations even if exploitability is still above 0.3% of
  the pot. Retrying would just reproduce the same result five times, so the
  number is kept in the file for `solver/accuracy.ts` to judge.
- **It does not schedule by machine size.** Every worker is assumed to fit
  one solve.
- **It does not guarantee exactly-once execution.** It guarantees
  exactly-once *results*, which is what matters (3.5).
- **It has not measured real multi-machine speed-up.** The tests prove that
  work is shared correctly across processes. A throughput number for 1/2/4/8
  real workers needs real 12 GB machines and is left for #7.
