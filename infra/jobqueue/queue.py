"""Queue contract, plus the in-memory reference backend the tests run against.

The contract (``Queue``) is what every backend must satisfy -- in-memory,
Postgres ``SKIP LOCKED``, Redis streams, a cloud queue. The tests in
``tests/test_jobqueue_queue.py`` are written against a ``queue_factory``
fixture so a second backend can be added by extending that fixture.

Delivery semantics: AT-LEAST-ONCE. A job may be handed out again after a lease
expires even if the first holder is still (slowly) working. Effectively-once
RESULTS come from the result store being idempotent, not from the queue.
"""

from __future__ import annotations

import enum
import random
from dataclasses import dataclass
from typing import Optional, Protocol, Sequence

from infra.jobqueue.clock import Clock
from infra.jobqueue.results import ResultRecord
from infra.jobqueue.spec import JobSpec


class JobState(str, enum.Enum):
    PENDING = "pending"  # claimable now, or once ``not_before`` passes (retry backoff)
    LEASED = "leased"    # held by one worker until ``lease_expires_at``
    DONE = "done"        # acked with a validated result record
    DEAD = "dead"        # attempts exhausted; parked for a human (dead-letter)


@dataclass(frozen=True)
class Job:
    job_id: str
    key: str                       # idempotency_key(spec)
    spec: JobSpec
    state: JobState
    attempts: int                  # number of times this job has been CLAIMED
    not_before: float              # earliest claim time (backoff); 0 = immediately
    lease_expires_at: Optional[float]
    leased_by: Optional[str]
    last_error: Optional[str]
    result: Optional[ResultRecord]


@dataclass(frozen=True)
class Lease:
    """Proof of ownership of one claim of one job.

    ``token`` is a fencing token: it must change on every claim, so a worker
    whose lease expired and was re-granted cannot ack/nack/heartbeat on the new
    holder's behalf.
    """

    job: Job
    token: str
    worker_id: str
    expires_at: float


@dataclass(frozen=True)
class EnqueueResult:
    job_id: str
    created: bool  # False when a job with the same idempotency key already existed


@dataclass(frozen=True)
class QueueStats:
    pending: int    # claimable now
    scheduled: int  # PENDING but not_before in the future (waiting out a backoff)
    leased: int
    done: int
    dead: int

    @property
    def total(self) -> int:
        return self.pending + self.scheduled + self.leased + self.done + self.dead


class LeaseLost(Exception):
    """The caller's lease expired or was superseded by a newer claim."""


class UnknownJob(KeyError):
    pass


@dataclass(frozen=True)
class RetryPolicy:
    """Exponential backoff with optional jitter.

    Attempt numbering is 1-based and counts CLAIMS, so a lease that expires
    because the worker was OOM-killed consumes an attempt exactly like an
    explicit nack. That is what stops a poison job (e.g. one that always
    exceeds memory) from cycling forever.

    Defaults are placeholders, sized from measured solves (DESIGN.md).
    """

    max_attempts: int = 5
    base_delay_s: float = 30.0
    multiplier: float = 2.0
    max_delay_s: float = 900.0
    jitter: float = 0.0  # fraction of the delay, e.g. 0.2 = +/-20%; tests use 0

    def delay_for(self, attempt: int, rng: Optional[random.Random] = None) -> float:
        """Backoff before the job may be claimed again after failing ``attempt``.

        With jitter 0: attempt 1 -> base, attempt 2 -> base*multiplier, ...,
        capped at max_delay_s.
        """
        raise NotImplementedError(
            "TODO(human): min(max_delay, base * multiplier**(attempt-1)), then apply jitter from rng"
        )


class Queue(Protocol):
    def enqueue(self, spec: JobSpec) -> EnqueueResult:
        """Add a job unless one with the same idempotency key exists (any state)."""
        ...

    def enqueue_many(self, specs: Sequence[JobSpec]) -> list[EnqueueResult]:
        ...

    def claim(self, worker_id: str) -> Optional[Lease]:
        """Lease one claimable job for ``visibility_timeout_s``, or None.

        Claimable = PENDING with not_before <= now, or LEASED with an expired
        lease. Among claimable jobs, the earliest-ENQUEUED wins (enqueue order
        is priority). Increments ``attempts``. A job whose attempts are already at
        ``max_attempts`` when its lease expires goes to DEAD instead.
        """
        ...

    def heartbeat(self, lease: Lease) -> Lease:
        """Extend a live lease by ``visibility_timeout_s`` from now. Raises LeaseLost."""
        ...

    def ack(self, lease: Lease, result: ResultRecord) -> None:
        """Mark DONE with its result record. Only after the result is durable. Raises LeaseLost."""
        ...

    def nack(self, lease: Lease, error: str) -> Job:
        """Record a failure: back to PENDING with backoff, or DEAD if attempts are exhausted.

        Returns the job's new state. Raises LeaseLost.
        """
        ...

    def get(self, job_id: str) -> Job:
        ...

    def find(self, key: str) -> Optional[Job]:
        """Look a job up by idempotency key."""
        ...

    def dead_letters(self) -> list[Job]:
        ...

    def redrive(self, job_id: str) -> Job:
        """Human action: move a DEAD job back to PENDING with attempts reset."""
        ...

    def stats(self) -> QueueStats:
        ...


class InMemoryQueue:
    """Reference backend: single process, thread-safe, no persistence.

    Exists so the contract can be pinned and the worker tested without a
    database. Implement this first; the real backend must pass the same tests.
    """

    def __init__(
        self,
        clock: Clock,
        visibility_timeout_s: float = 120.0,
        retry: RetryPolicy = RetryPolicy(),
        rng: Optional[random.Random] = None,
    ) -> None:
        self.clock = clock
        self.visibility_timeout_s = visibility_timeout_s
        self.retry = retry
        self.rng = rng or random.Random(0)
        # TODO(human): job table keyed by id + index by idempotency key, guarded by one threading.Lock.
        # (The constructor deliberately does not raise, so tests fail in their bodies, not in fixtures.)

    def enqueue(self, spec: JobSpec) -> EnqueueResult:
        raise NotImplementedError("TODO(human): dedupe on idempotency_key(spec) across ALL states, including DONE and DEAD")

    def enqueue_many(self, specs: Sequence[JobSpec]) -> list[EnqueueResult]:
        raise NotImplementedError("TODO(human): enqueue each, preserving order (order = priority)")

    def claim(self, worker_id: str) -> Optional[Lease]:
        raise NotImplementedError("TODO(human): pick the oldest claimable job, new fencing token, attempts += 1")

    def heartbeat(self, lease: Lease) -> Lease:
        raise NotImplementedError("TODO(human): token must match AND lease unexpired, else LeaseLost")

    def ack(self, lease: Lease, result: ResultRecord) -> None:
        raise NotImplementedError("TODO(human): verify token + expiry, then DONE with result")

    def nack(self, lease: Lease, error: str) -> Job:
        raise NotImplementedError("TODO(human): attempts >= max -> DEAD, else PENDING with not_before = now + delay_for(attempts)")

    def get(self, job_id: str) -> Job:
        raise NotImplementedError("TODO(human): return a snapshot; raise UnknownJob")

    def find(self, key: str) -> Optional[Job]:
        raise NotImplementedError("TODO(human): lookup by idempotency key")

    def dead_letters(self) -> list[Job]:
        raise NotImplementedError("TODO(human): all DEAD jobs")

    def redrive(self, job_id: str) -> Job:
        raise NotImplementedError("TODO(human): DEAD -> PENDING, attempts = 0, keep last_error for the record")

    def stats(self) -> QueueStats:
        raise NotImplementedError("TODO(human): count by state; split PENDING into pending/scheduled by not_before")
