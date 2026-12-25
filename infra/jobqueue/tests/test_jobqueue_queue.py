"""Queue contract. Every backend must pass these (see conftest.queue_factory).

Fixture constants: visibility timeout 120s; RetryPolicy(max_attempts=3,
base 30s, x2, cap 900s, no jitter).
"""

from __future__ import annotations

import random

import pytest

from infra.jobqueue.queue import JobState, LeaseLost, RetryPolicy
from infra.jobqueue.results import ResultRecord
from infra.jobqueue.spec import idempotency_key
from infra.jobqueue.tests.conftest import VISIBILITY_S
from infra.jobqueue.tests.fakes import make_spec


def record_for(spec) -> ResultRecord:
    key = idempotency_key(spec)
    return ResultRecord(key=key, sha256="0" * 64, size=55700, path=f"{spec.subgame}/{spec.flop}.ev.json")


# --- round trip ---------------------------------------------------------------


def test_enqueue_claim_ack_round_trip(queue):
    spec = make_spec()
    res = queue.enqueue(spec)
    assert res.created is True

    lease = queue.claim("w1")
    assert lease is not None
    assert lease.job.job_id == res.job_id
    assert lease.job.spec == spec
    assert lease.job.attempts == 1
    assert lease.worker_id == "w1"

    queue.ack(lease, record_for(spec))
    job = queue.get(res.job_id)
    assert job.state is JobState.DONE
    assert job.result == record_for(spec)
    assert queue.claim("w2") is None


def test_claim_on_empty_queue_returns_none(queue):
    assert queue.claim("w1") is None


def test_claim_order_is_enqueue_order(queue):
    # Order is priority: run-m87f.sh solves the two subgames carrying 95% of
    # traffic first because a partial batch is only readable per COMPLETE subgame.
    flops = ["AcQcTd", "AcQd5h", "Ac9c8d"]
    for f in flops:
        queue.enqueue(make_spec(flop=f))
    got = [queue.claim(f"w{i}").job.spec.flop for i in range(3)]
    assert got == flops


# --- visibility timeout / leases ----------------------------------------------


def test_claimed_job_is_invisible_to_other_workers_until_lease_expiry(queue, clock):
    queue.enqueue(make_spec())
    assert queue.claim("w1") is not None

    clock.advance(VISIBILITY_S - 1)
    assert queue.claim("w2") is None

    clock.advance(2)
    lease2 = queue.claim("w2")
    assert lease2 is not None
    assert lease2.worker_id == "w2"


def test_expired_lease_makes_job_reclaimable_and_counts_an_attempt(queue, clock):
    res = queue.enqueue(make_spec())
    first = queue.claim("w1")
    clock.advance(VISIBILITY_S + 1)

    second = queue.claim("w2")
    assert second is not None
    assert second.job.job_id == res.job_id
    assert second.job.attempts == 2
    assert second.token != first.token  # fencing token changes on every claim


def test_heartbeat_extends_the_lease(queue, clock):
    queue.enqueue(make_spec())
    lease = queue.claim("w1")

    clock.advance(VISIBILITY_S - 10)
    lease = queue.heartbeat(lease)
    clock.advance(VISIBILITY_S - 10)  # past the ORIGINAL expiry
    assert queue.claim("w2") is None
    assert lease.expires_at > clock.now()


def test_heartbeat_after_expiry_raises_lease_lost(queue, clock):
    queue.enqueue(make_spec())
    lease = queue.claim("w1")
    clock.advance(VISIBILITY_S + 1)
    with pytest.raises(LeaseLost):
        queue.heartbeat(lease)


def test_stale_lease_cannot_ack_after_job_was_reclaimed(queue, clock):
    spec = make_spec()
    res = queue.enqueue(spec)
    stale = queue.claim("w1")
    clock.advance(VISIBILITY_S + 1)
    fresh = queue.claim("w2")

    with pytest.raises(LeaseLost):
        queue.ack(stale, record_for(spec))
    with pytest.raises(LeaseLost):
        queue.nack(stale, "late failure")
    with pytest.raises(LeaseLost):
        queue.heartbeat(stale)

    job = queue.get(res.job_id)
    assert job.state is JobState.LEASED
    assert job.leased_by == "w2"

    queue.ack(fresh, record_for(spec))
    assert queue.get(res.job_id).state is JobState.DONE


# --- retries, backoff, dead letters -------------------------------------------


def test_retry_policy_delays_are_exponential_and_capped():
    p = RetryPolicy(max_attempts=10, base_delay_s=30, multiplier=2, max_delay_s=900, jitter=0)
    assert [p.delay_for(a) for a in range(1, 8)] == [30, 60, 120, 240, 480, 900, 900]


def test_retry_policy_jitter_stays_within_bounds():
    p = RetryPolicy(base_delay_s=100, multiplier=2, max_delay_s=10_000, jitter=0.2)
    rng = random.Random(42)
    delays = [p.delay_for(1, rng) for _ in range(200)]
    assert all(80 <= d <= 120 for d in delays)
    assert len(set(delays)) > 1  # jitter actually spreads retries (no thundering herd)


def test_nack_retries_with_backoff_then_dead_letters(queue, clock):
    res = queue.enqueue(make_spec())

    # attempt 1 fails -> wait 30s
    job = queue.nack(queue.claim("w1"), "exit 101")
    assert job.state is JobState.PENDING
    assert job.last_error == "exit 101"
    clock.advance(29)
    assert queue.claim("w1") is None
    clock.advance(1)

    # attempt 2 fails -> wait 60s
    job = queue.nack(queue.claim("w1"), "exit 101")
    assert job.state is JobState.PENDING
    clock.advance(59)
    assert queue.claim("w1") is None
    clock.advance(1)

    # attempt 3 = max_attempts -> dead-letter, never claimable again
    lease = queue.claim("w1")
    assert lease.job.attempts == 3
    job = queue.nack(lease, "exit 101")
    assert job.state is JobState.DEAD
    clock.advance(10_000)
    assert queue.claim("w1") is None
    assert [j.job_id for j in queue.dead_letters()] == [res.job_id]


def test_repeated_lease_expiry_is_a_poison_job_and_dead_letters(queue, clock):
    # A solve that OOM-kills its worker never nacks. Expiry must still consume
    # attempts, or the job cycles through the pool forever.
    res = queue.enqueue(make_spec())
    for _ in range(3):
        assert queue.claim("w") is not None
        clock.advance(VISIBILITY_S + 1)

    assert queue.claim("w") is None
    job = queue.get(res.job_id)
    assert job.state is JobState.DEAD
    assert queue.stats().dead == 1


def test_redrive_returns_a_dead_job_to_pending(queue, clock):
    res = queue.enqueue(make_spec())
    for _ in range(3):
        job = queue.nack(queue.claim("w"), "boom")
        clock.advance(10_000)
    assert job.state is JobState.DEAD

    job = queue.redrive(res.job_id)
    assert job.state is JobState.PENDING
    assert job.attempts == 0
    assert queue.claim("w").job.job_id == res.job_id


# --- idempotent submission ----------------------------------------------------


def test_duplicate_submit_of_same_key_creates_one_job(queue):
    first = queue.enqueue(make_spec())
    second = queue.enqueue(make_spec())
    assert first.created is True
    assert second.created is False
    assert second.job_id == first.job_id
    assert queue.stats().total == 1
    assert queue.find(idempotency_key(make_spec())).job_id == first.job_id


def test_enqueue_many_dedupes_within_the_batch(queue):
    results = queue.enqueue_many([make_spec("AcQcTd"), make_spec("AcQd5h"), make_spec("AcQcTd")])
    assert [r.created for r in results] == [True, True, False]
    assert results[2].job_id == results[0].job_id
    assert queue.stats().total == 2


def test_resubmitting_a_done_job_does_not_requeue_it(queue):
    spec = make_spec()
    queue.enqueue(spec)
    lease = queue.claim("w1")
    queue.ack(lease, record_for(spec))

    again = queue.enqueue(spec)
    assert again.created is False
    assert queue.claim("w2") is None


def test_new_solver_version_is_a_new_job(queue):
    a = queue.enqueue(make_spec(solver_version="solver@aaaa"))
    b = queue.enqueue(make_spec(solver_version="solver@bbbb"))
    assert a.created and b.created
    assert a.job_id != b.job_id


# --- stats --------------------------------------------------------------------


def test_stats_counts_every_state(queue, clock):
    flops = ["AcQcTd", "AcQd5h", "Ac9c8d", "Ac7d4h", "Ac4c2d"]
    queue.enqueue_many([make_spec(flop=f) for f in flops])

    # AcQcTd: poison -> dead after three expired leases
    for _ in range(3):
        assert queue.claim("w").job.spec.flop == "AcQcTd"
        clock.advance(VISIBILITY_S + 1)
    assert queue.claim("w").job.spec.flop == "AcQd5h"  # the dead job is skipped
    clock.advance(VISIBILITY_S + 1)                    # ...and AcQd5h's lease lapses too (attempt 1)

    done = queue.claim("w")                            # AcQd5h again, attempt 2
    queue.ack(done, record_for(done.job.spec))         # -> done
    queue.nack(queue.claim("w"), "boom")               # Ac9c8d -> scheduled (30s backoff)
    assert queue.claim("w").job.spec.flop == "Ac7d4h"  # -> leased
                                                       # Ac4c2d -> pending
    s = queue.stats()
    assert (s.pending, s.scheduled, s.leased, s.done, s.dead) == (1, 1, 1, 1, 1)
    assert s.total == 5
