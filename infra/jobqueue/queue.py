"""Queue contract, plus the in-memory reference backend the tests run against.

The contract (``Queue``) is what every backend must satisfy -- in-memory,
Postgres ``SKIP LOCKED``, Redis streams, a cloud queue. The tests in
``tests/test_jobqueue_queue.py`` are written against a ``queue_factory``
fixture so a second backend can be added by extending that fixture.

Backends: ``InMemoryQueue`` here (the reference; single process) and
``PostgresQueue`` in postgres.py (the production backend; many hosts).

Delivery semantics: AT-LEAST-ONCE. A job may be handed out again after a lease
expires even if the first holder is still (slowly) working. Effectively-once
RESULTS come from the result store being idempotent, not from the queue.
"""

from __future__ import annotations

import enum
import itertools
import random
import threading
import uuid
from dataclasses import dataclass
from typing import Optional, Protocol, Sequence

from infra.jobqueue.clock import Clock
from infra.jobqueue.results import ResultRecord
from infra.jobqueue.spec import JobSpec, idempotency_key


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
        capped at max_delay_s. With jitter j, the capped delay is scaled by a
        uniform factor in [1-j, 1+j], so jobs that failed together (a full
        disk, a database blip) do not all retry in the same second.
        """
        if attempt < 1:
            raise ValueError(f"attempt numbers start at 1, got {attempt}")
        delay = min(self.max_delay_s, self.base_delay_s * self.multiplier ** (attempt - 1))
        if self.jitter:
            r = rng or random.Random()
            delay *= 1.0 + r.uniform(-self.jitter, self.jitter)
        return max(0.0, delay)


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


def lease_expired_error(worker_id: Optional[str]) -> str:
    """The ``last_error`` recorded when a lease runs out without an ack or a
    nack -- almost always a worker that was killed (OOM, SIGKILL, power)."""
    return f"lease expired: worker {worker_id or '?'} stopped heartbeating (killed, OOM or hung)"


@dataclass
class _Row:
    """Mutable internal record. Never handed out: callers get frozen ``Job``s."""

    seq: int
    job_id: str
    key: str
    spec: JobSpec
    state: JobState = JobState.PENDING
    attempts: int = 0
    not_before: float = 0.0
    lease_expires_at: Optional[float] = None
    leased_by: Optional[str] = None
    token: Optional[str] = None
    last_error: Optional[str] = None
    result: Optional[ResultRecord] = None

    def snapshot(self) -> Job:
        return Job(
            job_id=self.job_id,
            key=self.key,
            spec=self.spec,
            state=self.state,
            attempts=self.attempts,
            not_before=self.not_before,
            lease_expires_at=self.lease_expires_at,
            leased_by=self.leased_by,
            last_error=self.last_error,
            result=self.result,
        )


class InMemoryQueue:
    """Reference backend: single process, thread-safe, no persistence.

    Exists so the contract can be pinned and the worker tested without a
    database. ``PostgresQueue`` (postgres.py) passes the same tests.

    One lock guards every public method, so each method is one atomic step:
    the expiry check, the token check and the state change can never be
    interleaved with another caller's.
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
        self._lock = threading.Lock()
        self._rows: dict[str, _Row] = {}
        self._by_key: dict[str, str] = {}
        self._seq = itertools.count()

    # --- internal (call with the lock held) ----------------------------------

    def _reap(self, now: float) -> None:
        """Settle every lease that has run out. Expiry already consumed an
        attempt (attempts counts claims), so an exhausted job goes to DEAD and
        any other goes back to PENDING, claimable at once."""
        for row in self._rows.values():
            if row.state is JobState.LEASED and row.lease_expires_at is not None and row.lease_expires_at <= now:
                row.last_error = lease_expired_error(row.leased_by)
                row.state = JobState.DEAD if row.attempts >= self.retry.max_attempts else JobState.PENDING
                row.not_before = now
                row.lease_expires_at = None
                row.leased_by = None
                row.token = None

    def _live_row(self, lease: Lease, now: float) -> _Row:
        """The row ``lease`` still owns, or LeaseLost. Token AND expiry are
        checked together, under the lock."""
        row = self._rows.get(lease.job.job_id)
        if (
            row is None
            or row.state is not JobState.LEASED
            or row.token != lease.token
            or row.lease_expires_at is None
            or row.lease_expires_at <= now
        ):
            raise LeaseLost(f"job {lease.job.job_id}: lease {lease.token[:8]} is no longer held")
        return row

    # --- contract ------------------------------------------------------------

    def enqueue(self, spec: JobSpec) -> EnqueueResult:
        key = idempotency_key(spec)
        with self._lock:
            existing = self._by_key.get(key)
            if existing is not None:
                return EnqueueResult(job_id=existing, created=False)
            job_id = uuid.uuid4().hex
            self._rows[job_id] = _Row(seq=next(self._seq), job_id=job_id, key=key, spec=spec)
            self._by_key[key] = job_id
            return EnqueueResult(job_id=job_id, created=True)

    def enqueue_many(self, specs: Sequence[JobSpec]) -> list[EnqueueResult]:
        return [self.enqueue(s) for s in specs]

    def claim(self, worker_id: str) -> Optional[Lease]:
        with self._lock:
            now = self.clock.now()
            self._reap(now)
            claimable = [r for r in self._rows.values() if r.state is JobState.PENDING and r.not_before <= now]
            if not claimable:
                return None
            row = min(claimable, key=lambda r: r.seq)
            row.state = JobState.LEASED
            row.attempts += 1
            row.token = uuid.uuid4().hex
            row.leased_by = worker_id
            row.lease_expires_at = now + self.visibility_timeout_s
            return Lease(job=row.snapshot(), token=row.token, worker_id=worker_id, expires_at=row.lease_expires_at)

    def heartbeat(self, lease: Lease) -> Lease:
        with self._lock:
            now = self.clock.now()
            row = self._live_row(lease, now)
            row.lease_expires_at = now + self.visibility_timeout_s
            return Lease(job=row.snapshot(), token=row.token, worker_id=lease.worker_id, expires_at=row.lease_expires_at)

    def ack(self, lease: Lease, result: ResultRecord) -> None:
        with self._lock:
            row = self._live_row(lease, self.clock.now())
            if result.key != row.key:
                raise ValueError(f"result is for key {result.key[:12]}, job {row.job_id} is key {row.key[:12]}")
            row.state = JobState.DONE
            row.result = result
            row.lease_expires_at = None
            row.token = None

    def nack(self, lease: Lease, error: str) -> Job:
        with self._lock:
            now = self.clock.now()
            row = self._live_row(lease, now)
            row.last_error = error
            row.lease_expires_at = None
            row.token = None
            row.leased_by = None
            if row.attempts >= self.retry.max_attempts:
                row.state = JobState.DEAD
            else:
                row.state = JobState.PENDING
                row.not_before = now + self.retry.delay_for(row.attempts, self.rng)
            return row.snapshot()

    def get(self, job_id: str) -> Job:
        with self._lock:
            self._reap(self.clock.now())
            row = self._rows.get(job_id)
            if row is None:
                raise UnknownJob(job_id)
            return row.snapshot()

    def find(self, key: str) -> Optional[Job]:
        with self._lock:
            self._reap(self.clock.now())
            job_id = self._by_key.get(key)
            return self._rows[job_id].snapshot() if job_id else None

    def dead_letters(self) -> list[Job]:
        with self._lock:
            self._reap(self.clock.now())
            rows = sorted((r for r in self._rows.values() if r.state is JobState.DEAD), key=lambda r: r.seq)
            return [r.snapshot() for r in rows]

    def redrive(self, job_id: str) -> Job:
        with self._lock:
            now = self.clock.now()
            self._reap(now)
            row = self._rows.get(job_id)
            if row is None:
                raise UnknownJob(job_id)
            if row.state is not JobState.DEAD:
                raise ValueError(f"job {job_id} is {row.state.value}, only dead jobs can be redriven")
            row.state = JobState.PENDING
            row.attempts = 0
            row.not_before = now
            return row.snapshot()  # last_error kept for the record

    def stats(self) -> QueueStats:
        with self._lock:
            now = self.clock.now()
            self._reap(now)
            counts = {"pending": 0, "scheduled": 0, "leased": 0, "done": 0, "dead": 0}
            for r in self._rows.values():
                if r.state is JobState.PENDING:
                    counts["pending" if r.not_before <= now else "scheduled"] += 1
                else:
                    counts[r.state.value] += 1
            return QueueStats(**counts)
