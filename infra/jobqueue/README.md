# infra/jobqueue

A job queue and worker pool for the offline postflop precompute: one job is one
`root-ev` solve of one (subgame, flop). Issue #3. Built with AI coding agents.

**Start with [`EXPLAINER.md`](EXPLAINER.md)**: what it is for, how a job flows,
every design choice with the alternatives, failure handling, and how to run it.

- [`PARALLELISM.md`](PARALLELISM.md): issue #4, running several solves at once
  on one machine (RAM-capped workers, threads per solve), why, the
  alternatives, and how it is checked and measured.

- `DESIGN.md`: the engineering spec: measured runtimes, why the shell batch is
  fragile, requirements, lifecycle, Kubernetes, metrics, and the decisions on
  its open questions.
- `REVIEW_HINTS.md`: the review checklist the implementation was held to.

## Run the tests

From the repo root:

```sh
.venv/bin/python -m pytest infra/jobqueue -q
```

Without a database, the Postgres cases skip. To run everything, start a
throwaway Postgres and point `JOBQUEUE_TEST_DSN` at it:

```sh
docker run -d --rm --name jobqueue-test-pg -e POSTGRES_PASSWORD=jqtest \
    -e POSTGRES_USER=jq -e POSTGRES_DB=jq -p 127.0.0.1:55444:5432 postgres:16-alpine
JOBQUEUE_TEST_DSN=postgresql://jq:jqtest@127.0.0.1:55444/jq .venv/bin/python -m pytest infra/jobqueue -q
docker stop jobqueue-test-pg     # --rm deletes it
```

CI runs both halves in `.github/workflows/jobqueue.yml`.

## Layout

| File | What |
|---|---|
| `spec.py` | `JobSpec` (validated), `idempotency_key` |
| `queue.py` | `Queue` protocol, `Job`/`Lease`/`QueueStats`, `RetryPolicy`, `InMemoryQueue` (reference backend) |
| `postgres.py` | `PostgresQueue`: the production backend (`SKIP LOCKED`) |
| `results.py` | `ResultStore` protocol, `FilesystemResultStore`, `validate_root_ev_output` |
| `solver.py` | `SolverRunner` protocol, `RootEvSubprocessRunner` (sets `RAYON_NUM_THREADS`, records peak RSS) |
| `resources.py` | RAM/core detection and `plan_concurrency`: how many workers × threads (#4) |
| `benchmark.py` | `python -m infra.jobqueue.benchmark`: queue throughput harness, quiet-window only (#4) |
| `worker.py` | `Worker`: claim, solve, store, ack, with a heartbeat thread |
| `plan.py` | `plan_jobs`: subgame dirs × flop list, which becomes the job specs |
| `version.py` | `solver_version`: what "the same solver" means |
| `cli.py`, `__main__.py` | `python -m infra.jobqueue enqueue / work / status / redrive` |
| `clock.py` | `Clock` protocol, `SystemClock` |
| `tests/fakes.py` | `FakeClock`, `FakeSolver`, fixtures |
| `tests/stub_root_ev.py` | a `root-ev` stand-in with the same CLI, for process-level tests |
| `PARALLELISM.md` | the #4 write-up: what, why, alternatives, knobs, measurement |
| `../../solver/benches/queue-equivalence.sh` | queue outputs must be byte-identical to solo solves (#4) |
| `tests/test_jobqueue_*.py` | the behaviour, one file per area |
