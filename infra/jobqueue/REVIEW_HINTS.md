# Review hints: what to watch for while implementing

Short and opinionated. Each item is a way this kind of code looks right and
still loses or duplicates work.

## Leases and clocks
- **One clock decides expiry.** For a multi-host backend, compare leases
  against the store's clock (`now()` in Postgres, server time in Redis), never
  against each worker's own `time.time()`. Skew between hosts produces two
  live holders.
- **Check expiry and the token in the same atomic step as the write.** If you
  read the row, check `expires_at`, and then `UPDATE` it separately, someone
  can reclaim the job in between (TOCTOU). Use one guarded statement:
  `UPDATE … WHERE id=? AND token=? AND lease_expires_at > now()`, then check
  the rowcount.
- **The fencing token changes on every claim.** `worker_id` cannot serve as
  the token, because the same worker can lose a lease and claim the job back.
- **The heartbeat interval has to be well under the visibility timeout** (for
  example 30s against 120s), and a failed heartbeat has to stop the worker
  from acking. Stop the heartbeat thread in a `finally` block, so that an
  exception doesn't leave it extending a lease for a job nobody is working on.
- `time.monotonic()` is fine for durations. It is meaningless across processes.

## Ordering and durability
- **Write durably, then ack.** If the ack comes first and the process dies
  before the write, the result is gone and the job is DONE. Writing first can
  at worst redo one solve.
- **Atomic output:** write to a temp file in the *same directory*, `flush`,
  `os.fsync(fd)`, `os.replace(tmp, final)`, then `fsync` the directory fd.
  `os.replace` across filesystems is not atomic. A temp file in `/tmp` is
  usually on a different filesystem.
- **The meta sidecar and the output can't both be replaced in one atomic
  step.** Decide which one is authoritative. Suggested: write the output
  first, then the meta, and on read count an output only when the meta's
  sha256 matches the bytes. A crash between the two writes then reads as "not
  done", which is the safe direction.
- Clean up stray `*.tmp*` files on startup, or ignore them. They must never
  count.
- Don't let `root-ev` write into the result store. Give it a private scratch
  directory and copy the bytes in through `put`, because it writes
  non-atomically (`root-ev.rs:103`).

## Idempotency
- **Dedupe across every state, DONE and DEAD included.** Resubmitting a
  finished batch has to be a no-op, not a second solve.
- **The key has to include the solver version.** Without it, a rebuilt binary
  silently reuses old outputs, or old outputs satisfy the new plan.
- Canonicalise before hashing (`json.dumps(sort_keys=True, separators=(",",
  ":"))`). Hashing the raw bytes of the config file makes the key depend on
  whitespace.
- `put` of identical bytes should be a no-op that returns an equal record.
  `put` of *different* valid bytes for the same key means the solver is
  nondeterministic (rayon reduction order can do this). Decide whether that
  case overwrites, keeps the first, or raises, and log it either way.

## Retries and poison jobs
- **Lease expiry consumes an attempt.** Otherwise a job that OOM-kills its
  worker (11.2 GB peak) cycles through the pool forever.
- **Add jitter to the backoff.** Without it, every job that failed together
  (DB blip, full disk) retries together.
- An empty queue needs backoff too. Twenty idle workers polling every 100ms
  amounts to a load test of your database.
- Keep `last_error` short (the log tail), but keep it. A dead letter with no
  reason sends someone digging through logs.
- Consider failing fast on deterministic errors (exit 2 is a usage error).
  Retrying those 5 times wastes 4 attempts. This is open question 9 in
  DESIGN.md.

## Completion
- **The completion count comes from `ResultStore.count_valid(plan)`.** The
  queue's DONE count is a cached summary. An exit status is no evidence at
  all.
- Re-validate on read, not only on write. Files can be truncated by a copy or
  sync after the fact.
- Report completion per subgame. Under docs/14's partial-batch rule, only a
  COMPLETE subgame may be read, so "73/100" tells nobody whether anything is
  usable.

## Concurrency in the in-memory backend
- One `threading.Lock` around every public method. Return frozen snapshots
  (`dataclasses.replace`), never live internal objects a caller could mutate.

## Tests
- Don't loosen a test to make it pass. If a test pins the wrong behaviour
  (open questions 7 and 8 are the likeliest candidates), change it
  deliberately and say why in the commit.
- When you add the real backend to `queue_factory`, make it skip cleanly when
  no database is reachable, so the in-memory suite keeps running everywhere.
