"""Worker behaviour against the in-memory queue, a real filesystem store and a
fake solver. Covers the issue's demo criteria: kill a worker mid-job -> job
retried; resubmit the same job -> no duplicate output."""

from __future__ import annotations

from collections import deque

import pytest

from infra.jobqueue.queue import InMemoryQueue, JobState
from infra.jobqueue.tests.conftest import RETRY, VISIBILITY_S
from infra.jobqueue.tests.fakes import FakeSolver, SimulatedCrash, make_spec, root_ev_bytes
from infra.jobqueue.worker import Worker

FLOPS = ["AcQcTd", "AcQd5h", "Ac9c8d", "Ac7d4h"]


@pytest.fixture
def make_worker(queue, store, clock, tmp_path):
    def make(worker_id="w1", solver=None, q=None):
        return Worker(
            worker_id=worker_id,
            queue=q or queue,
            runner=solver or FakeSolver(),
            store=store,
            clock=clock,
            scratch_root=tmp_path / "scratch" / worker_id,
        )

    return make


def test_empty_queue_returns_false_without_solving(make_worker):
    solver = FakeSolver()
    assert make_worker(solver=solver).run_once() is False
    assert solver.calls == []


def test_happy_path_stores_then_acks(queue, store, make_worker):
    spec = make_spec()
    res = queue.enqueue(spec)

    assert make_worker().run_once() is True

    job = queue.get(res.job_id)
    assert job.state is JobState.DONE
    assert store.has_valid(spec)
    assert job.result == store.get(spec)


def test_solver_failure_is_nacked_then_retried_after_backoff(queue, store, clock, make_worker):
    spec = make_spec()
    res = queue.enqueue(spec)
    w = make_worker(solver=FakeSolver(script=deque(["fail"])))

    assert w.run_once() is True
    job = queue.get(res.job_id)
    assert job.state is JobState.PENDING
    assert job.attempts == 1
    assert job.last_error  # carries something a human can act on
    assert store.count_valid([spec]) == 0

    assert w.run_once() is False  # still backing off
    clock.advance(RETRY.base_delay_s)
    assert w.run_once() is True
    assert queue.get(res.job_id).state is JobState.DONE
    assert store.count_valid([spec]) == 1


@pytest.mark.parametrize("lie", ["corrupt", "wrong_flop"])
def test_exit_zero_with_bad_output_is_nacked_never_acked(queue, store, make_worker, lie):
    # Completion is a count of valid outputs, never an exit status.
    spec = make_spec()
    res = queue.enqueue(spec)

    make_worker(solver=FakeSolver(script=deque([lie]))).run_once()

    job = queue.get(res.job_id)
    assert job.state is JobState.PENDING
    assert job.result is None
    assert store.count_valid([spec]) == 0


def test_worker_killed_mid_job_is_retried_by_another_worker(queue, store, clock, make_worker):
    spec = make_spec()
    res = queue.enqueue(spec)

    with pytest.raises(SimulatedCrash):
        make_worker("w1", solver=FakeSolver(script=deque(["crash"]))).run_once()
    assert queue.get(res.job_id).state is JobState.LEASED
    assert store.count_valid([spec]) == 0

    w2 = make_worker("w2")
    assert w2.run_once() is False  # w1's lease is still live
    clock.advance(VISIBILITY_S + 1)
    assert w2.run_once() is True

    job = queue.get(res.job_id)
    assert job.state is JobState.DONE
    assert job.attempts == 2
    assert store.count_valid([spec]) == 1


def test_existing_valid_output_is_acked_without_solving(queue, store, make_worker):
    spec = make_spec()
    store.put(spec, root_ev_bytes(spec))
    res = queue.enqueue(spec)
    solver = FakeSolver()

    assert make_worker(solver=solver).run_once() is True
    assert solver.calls == []
    assert queue.get(res.job_id).state is JobState.DONE


def test_resubmitting_the_same_job_produces_no_duplicate_output(queue, store, make_worker):
    spec = make_spec()
    solver = FakeSolver()
    w = make_worker(solver=solver)

    queue.enqueue(spec)
    w.run_once()
    sha = store.get(spec).sha256

    queue.enqueue(spec)
    assert w.run_once() is False
    assert len(solver.calls) == 1
    assert sorted(p.name for p in (store.root / spec.subgame).glob("*.ev.json")) == ["AcQcTd.ev.json"]
    assert store.get(spec).sha256 == sha


def test_poison_job_dead_letters_after_max_attempts(queue, store, clock, make_worker):
    spec = make_spec()
    res = queue.enqueue(spec)
    solver = FakeSolver(script=deque(["fail"] * 10))
    w = make_worker(solver=solver)

    for _ in range(10):
        w.run_once()
        clock.advance(RETRY.max_delay_s)

    assert len(solver.calls) == RETRY.max_attempts
    assert queue.get(res.job_id).state is JobState.DEAD
    assert store.count_valid([spec]) == 0


def test_progress_survives_losing_the_queue(store, clock, make_worker):
    # Resumability lives in the RESULT STORE, not in queue state: re-planning
    # the whole batch into a brand-new queue must only solve what is missing.
    specs = [make_spec(flop=f) for f in FLOPS]
    q1 = InMemoryQueue(clock=clock, visibility_timeout_s=VISIBILITY_S, retry=RETRY)
    q1.enqueue_many(specs)
    first = FakeSolver()
    w1 = make_worker("w1", solver=first, q=q1)
    w1.run_once()
    w1.run_once()
    assert store.count_valid(specs) == 2

    q2 = InMemoryQueue(clock=clock, visibility_timeout_s=VISIBILITY_S, retry=RETRY)
    q2.enqueue_many(specs)
    second = FakeSolver()
    w2 = make_worker("w2", solver=second, q=q2)
    while w2.run_once():
        pass

    assert store.count_valid(specs) == 4
    assert [s.flop for s in second.calls] == FLOPS[2:]
