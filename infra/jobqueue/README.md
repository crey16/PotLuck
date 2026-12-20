# infra/jobqueue

A job queue and worker pool for the offline postflop precompute: one job is one
`root-ev` solve of one (subgame, flop). Issue #3.

**Status: scaffolding.** The types and protocols are real. Every behaviour
body raises `NotImplementedError("TODO(human): …")`, and the tests define what
it has to do. The implementation is human-written (the issue is labelled
`human-written`).

- `DESIGN.md`: the compute unit with measured runtimes, why the shell batch
  is fragile, the requirements, the backend options (the choice is still
  open), the lifecycle, Kubernetes and metrics, and open questions.
- `REVIEW_HINTS.md`: what to check while implementing it.

## Run the tests

From the repo root:

```sh
.venv/bin/python -m pytest infra/jobqueue -q
```

Today all 55 fail with `NotImplementedError: TODO(human): …`. That is the
expected state. To confirm nothing fails for any other reason (an import
error, a bad fixture):

```sh
.venv/bin/python -m pytest infra/jobqueue -q --tb=line | grep -c "NotImplementedError: TODO(human)"   # 55
```

No dependencies beyond pytest. `pyproject.toml` already puts the repo root on
`sys.path`.

## Layout

| File | What |
|---|---|
| `spec.py` | `JobSpec`, `idempotency_key` |
| `queue.py` | `Queue` protocol, `Job`/`Lease`/`QueueStats`, `RetryPolicy`, `InMemoryQueue` (reference backend) |
| `results.py` | `ResultStore` protocol, `FilesystemResultStore`, `validate_root_ev_output` |
| `solver.py` | `SolverRunner` protocol, `RootEvSubprocessRunner` (real subprocess glue, already written) |
| `worker.py` | `Worker`: claim, solve, store, ack |
| `plan.py` | `plan_jobs`: subgame dirs × flop list, which becomes the job specs |
| `clock.py` | `Clock` protocol, `SystemClock` |
| `tests/fakes.py` | `FakeClock`, `FakeSolver` (scripted ok/fail/corrupt/wrong_flop/crash), fixtures |
| `tests/test_jobqueue_*.py` | the behaviour, one file per module |

## Suggested order

1. `idempotency_key` and `RetryPolicy.delay_for`: pure functions.
2. `validate_root_ev_output`, then `FilesystemResultStore`.
3. `InMemoryQueue`: it pins the contract.
4. `plan_jobs`, then `Worker.run_once`.
5. The real backend. Add it to `queue_factory` in `tests/conftest.py` so the
   whole contract suite runs against it too.
