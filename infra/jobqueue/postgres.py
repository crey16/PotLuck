"""Postgres backend for the job queue: ``SELECT ... FOR UPDATE SKIP LOCKED``.

This is the production backend (DESIGN.md §6, option A). It must pass the
same contract suite as ``InMemoryQueue`` -- ``tests/conftest.py`` runs every
queue and worker test against both when ``JOBQUEUE_TEST_DSN`` is set.

Design points, each pinned by a test:

* **One table, one row per job.** ``key`` is UNIQUE, so idempotent enqueue is
  ``INSERT ... ON CONFLICT (key) DO NOTHING`` -- across every state, DONE and
  DEAD included.
* **Claim is one statement.** The oldest claimable row is selected
  ``FOR UPDATE SKIP LOCKED`` and updated in the same statement, so two workers
  can never claim the same row and never wait on each other.
* **Every lease check is a guarded UPDATE** (``WHERE token = ? AND
  lease_expires_at > now``) whose rowcount is the answer. There is no
  read-then-write window (REVIEW_HINTS.md, TOCTOU).
* **One clock.** In production ``now`` is the DATABASE's clock, read inside
  the same transaction, so skew between worker hosts cannot create two live
  lease holders. Tests inject a ``FakeClock`` instead.
* **Not the app's database.** This backend is meant for a small Postgres run
  beside the workers (docker locally, a StatefulSet for #7), never the
  production Supabase project. The CLI refuses Supabase hosts.

Times are stored as epoch seconds (``double precision``) so that the clock
can be injected; ``enqueued_at``/``updated_at`` are real timestamps for humans
reading the table with ``psql``.
"""

from __future__ import annotations

import random
import re
import threading
import uuid
from typing import Any, Optional, Sequence

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from infra.jobqueue.clock import Clock
from infra.jobqueue.queue import (
    EnqueueResult,
    Job,
    JobState,
    Lease,
    LeaseLost,
    QueueStats,
    RetryPolicy,
    UnknownJob,
)
from infra.jobqueue.results import ResultRecord
from infra.jobqueue.spec import JobSpec, idempotency_key

_SCHEMA_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")

# Arbitrary constant: serialises concurrent CREATE ... IF NOT EXISTS from many
# workers starting at once (which can otherwise collide in pg_type).
_DDL_LOCK = 0x6A6F6271  # "jobq"

_DDL = """
CREATE SCHEMA IF NOT EXISTS {schema};
CREATE TABLE IF NOT EXISTS {schema}.jobs (
    seq              bigserial PRIMARY KEY,          -- enqueue order = priority
    job_id           text NOT NULL UNIQUE,
    key              text NOT NULL UNIQUE,           -- idempotency key
    subgame          text NOT NULL,
    flop             text NOT NULL,
    spec             jsonb NOT NULL,
    state            text NOT NULL DEFAULT 'pending'
                     CHECK (state IN ('pending', 'leased', 'done', 'dead')),
    attempts         integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
    not_before       double precision NOT NULL DEFAULT 0,
    lease_expires_at double precision,
    leased_by        text,
    token            text,
    last_error       text,
    result           jsonb,
    enqueued_at      timestamptz NOT NULL DEFAULT now(),
    updated_at       timestamptz NOT NULL DEFAULT now(),
    CHECK ((state = 'leased') = (token IS NOT NULL AND lease_expires_at IS NOT NULL)),
    CHECK (state <> 'done' OR result IS NOT NULL)
);
CREATE INDEX IF NOT EXISTS jobs_claimable_idx ON {schema}.jobs (seq) WHERE state = 'pending';
CREATE INDEX IF NOT EXISTS jobs_leased_idx ON {schema}.jobs (lease_expires_at) WHERE state = 'leased';
"""


def _row_to_job(row: dict) -> Job:
    return Job(
        job_id=row["job_id"],
        key=row["key"],
        spec=JobSpec.from_json(row["spec"]),
        state=JobState(row["state"]),
        attempts=row["attempts"],
        not_before=row["not_before"],
        lease_expires_at=row["lease_expires_at"],
        leased_by=row["leased_by"],
        last_error=row["last_error"],
        result=ResultRecord.from_json(row["result"]) if row["result"] is not None else None,
    )


class PostgresQueue:
    """``Queue`` backed by one Postgres table. Thread-safe within a process
    (one connection, one lock -- the worker's heartbeat thread shares it);
    safe across any number of processes and hosts (row locks + SKIP LOCKED).
    """

    def __init__(
        self,
        dsn: str,
        schema: str = "jobqueue",
        clock: Optional[Clock] = None,
        visibility_timeout_s: float = 120.0,
        retry: RetryPolicy = RetryPolicy(),
        rng: Optional[random.Random] = None,
        create_schema: bool = True,
    ) -> None:
        if not _SCHEMA_RE.match(schema):
            raise ValueError(f"schema name {schema!r} must match {_SCHEMA_RE.pattern}")
        self.dsn = dsn
        self.schema = schema
        self.clock = clock
        self.visibility_timeout_s = visibility_timeout_s
        self.retry = retry
        self.rng = rng or random.Random()
        self._mu = threading.Lock()
        self._conn: Optional[psycopg.Connection] = None
        self._jobs = sql.SQL("{}.jobs").format(sql.Identifier(schema))
        if create_schema:
            self.ensure_schema()

    # --- plumbing ------------------------------------------------------------

    def _connection(self) -> psycopg.Connection:
        if self._conn is None or self._conn.closed or self._conn.broken:
            self._conn = psycopg.connect(self.dsn, autocommit=True, row_factory=dict_row)
        return self._conn

    def close(self) -> None:
        with self._mu:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def ensure_schema(self) -> None:
        """Idempotent: safe to call from every worker at startup."""
        ddl = sql.SQL(_DDL).format(schema=sql.Identifier(self.schema))
        with self._mu:
            conn = self._connection()
            with conn.transaction():
                conn.execute("SELECT pg_advisory_xact_lock(%s)", (_DDL_LOCK,))
                conn.execute(ddl)

    def _q(self, text: str) -> sql.Composed:
        return sql.SQL(text).format(jobs=self._jobs)

    def _now(self, conn: psycopg.Connection) -> float:
        if self.clock is not None:
            return float(self.clock.now())
        # now() is the transaction start time on the DATABASE host: one clock
        # for every worker, whatever their own clocks say.
        return float(conn.execute("SELECT extract(epoch FROM now())::float8 AS t").fetchone()["t"])

    def _reap(self, conn: psycopg.Connection, now: float) -> None:
        """Settle every lease that has run out. Expiry already consumed an
        attempt (attempts counts claims): exhausted -> DEAD, else -> PENDING,
        claimable at once. Same rule as InMemoryQueue._reap."""
        conn.execute(
            self._q(
                """
                UPDATE {jobs}
                   SET state = CASE WHEN attempts >= %(max)s THEN 'dead' ELSE 'pending' END,
                       last_error = 'lease expired: worker ' || coalesce(leased_by, '?')
                                    || ' stopped heartbeating (killed, OOM or hung)',
                       not_before = %(now)s,
                       lease_expires_at = NULL, leased_by = NULL, token = NULL,
                       updated_at = now()
                 WHERE state = 'leased' AND lease_expires_at <= %(now)s
                """
            ),
            {"max": self.retry.max_attempts, "now": now},
        )

    # --- contract ------------------------------------------------------------

    def enqueue(self, spec: JobSpec) -> EnqueueResult:
        return self.enqueue_many([spec])[0]

    def enqueue_many(self, specs: Sequence[JobSpec]) -> list[EnqueueResult]:
        """One transaction, in order: rows inserted earlier get lower ``seq``,
        so the caller's order is the claim order."""
        out: list[EnqueueResult] = []
        insert = self._q(
            """
            INSERT INTO {jobs} (job_id, key, subgame, flop, spec)
            VALUES (%(job_id)s, %(key)s, %(subgame)s, %(flop)s, %(spec)s)
            ON CONFLICT (key) DO NOTHING
            RETURNING job_id
            """
        )
        lookup = self._q("SELECT job_id FROM {jobs} WHERE key = %s")
        with self._mu:
            conn = self._connection()
            with conn.transaction():
                for spec in specs:
                    key = idempotency_key(spec)
                    row = conn.execute(
                        insert,
                        {
                            "job_id": uuid.uuid4().hex,
                            "key": key,
                            "subgame": spec.subgame,
                            "flop": spec.flop,
                            "spec": Jsonb(spec.to_json()),
                        },
                    ).fetchone()
                    if row is not None:
                        out.append(EnqueueResult(job_id=row["job_id"], created=True))
                    else:
                        existing = conn.execute(lookup, (key,)).fetchone()
                        out.append(EnqueueResult(job_id=existing["job_id"], created=False))
        return out

    def claim(self, worker_id: str) -> Optional[Lease]:
        token = uuid.uuid4().hex
        with self._mu:
            conn = self._connection()
            with conn.transaction():
                now = self._now(conn)
                self._reap(conn, now)
                row = conn.execute(
                    self._q(
                        """
                        WITH c AS (
                            SELECT seq FROM {jobs}
                             WHERE state = 'pending' AND not_before <= %(now)s
                             ORDER BY seq
                             FOR UPDATE SKIP LOCKED
                             LIMIT 1
                        )
                        UPDATE {jobs} j
                           SET state = 'leased', attempts = j.attempts + 1, token = %(token)s,
                               leased_by = %(worker)s, lease_expires_at = %(now)s + %(vis)s,
                               updated_at = now()
                          FROM c
                         WHERE j.seq = c.seq
                        RETURNING j.*
                        """
                    ),
                    {"now": now, "token": token, "worker": worker_id, "vis": self.visibility_timeout_s},
                ).fetchone()
        if row is None:
            return None
        job = _row_to_job(row)
        return Lease(job=job, token=token, worker_id=worker_id, expires_at=row["lease_expires_at"])

    _GUARD = "job_id = %(job_id)s AND state = 'leased' AND token = %(token)s AND lease_expires_at > %(now)s"

    def heartbeat(self, lease: Lease) -> Lease:
        with self._mu:
            conn = self._connection()
            with conn.transaction():
                now = self._now(conn)
                row = conn.execute(
                    self._q(
                        "UPDATE {jobs} SET lease_expires_at = %(now)s + %(vis)s, updated_at = now() "
                        "WHERE " + self._GUARD + " RETURNING *"
                    ),
                    {"now": now, "vis": self.visibility_timeout_s, "job_id": lease.job.job_id, "token": lease.token},
                ).fetchone()
        if row is None:
            raise LeaseLost(f"job {lease.job.job_id}: lease {lease.token[:8]} is no longer held")
        return Lease(job=_row_to_job(row), token=lease.token, worker_id=lease.worker_id, expires_at=row["lease_expires_at"])

    def ack(self, lease: Lease, result: ResultRecord) -> None:
        if result.key != lease.job.key:
            raise ValueError(f"result is for key {result.key[:12]}, job {lease.job.job_id} is key {lease.job.key[:12]}")
        with self._mu:
            conn = self._connection()
            with conn.transaction():
                now = self._now(conn)
                cur = conn.execute(
                    self._q(
                        "UPDATE {jobs} SET state = 'done', result = %(result)s, lease_expires_at = NULL, "
                        "token = NULL, updated_at = now() WHERE " + self._GUARD
                    ),
                    {"now": now, "result": Jsonb(result.to_json()), "job_id": lease.job.job_id, "token": lease.token},
                )
                if cur.rowcount != 1:
                    raise LeaseLost(f"job {lease.job.job_id}: lease {lease.token[:8]} is no longer held")

    def nack(self, lease: Lease, error: str) -> Job:
        # attempts only changes on claim, and the token pins this claim, so
        # lease.job.attempts is the row's attempts whenever the guard matches.
        attempts = lease.job.attempts
        dead = attempts >= self.retry.max_attempts
        with self._mu:
            conn = self._connection()
            with conn.transaction():
                now = self._now(conn)
                delay = 0.0 if dead else self.retry.delay_for(attempts, self.rng)
                row = conn.execute(
                    self._q(
                        "UPDATE {jobs} SET state = %(state)s, last_error = %(error)s, not_before = %(nb)s, "
                        "lease_expires_at = NULL, leased_by = NULL, token = NULL, updated_at = now() "
                        "WHERE " + self._GUARD + " RETURNING *"
                    ),
                    {
                        "state": "dead" if dead else "pending",
                        "error": error,
                        "nb": now if dead else now + delay,
                        "now": now,
                        "job_id": lease.job.job_id,
                        "token": lease.token,
                    },
                ).fetchone()
        if row is None:
            raise LeaseLost(f"job {lease.job.job_id}: lease {lease.token[:8]} is no longer held")
        return _row_to_job(row)

    def _read(self, query: str, params: Any = None) -> list[dict]:
        """Reap, then read, in one transaction -- so a job whose lease ran out
        reads as PENDING/DEAD even if no worker has called claim since."""
        with self._mu:
            conn = self._connection()
            with conn.transaction():
                self._reap(conn, self._now(conn))
                return conn.execute(self._q(query), params).fetchall()

    def get(self, job_id: str) -> Job:
        rows = self._read("SELECT * FROM {jobs} WHERE job_id = %s", (job_id,))
        if not rows:
            raise UnknownJob(job_id)
        return _row_to_job(rows[0])

    def find(self, key: str) -> Optional[Job]:
        rows = self._read("SELECT * FROM {jobs} WHERE key = %s", (key,))
        return _row_to_job(rows[0]) if rows else None

    def dead_letters(self) -> list[Job]:
        return [_row_to_job(r) for r in self._read("SELECT * FROM {jobs} WHERE state = 'dead' ORDER BY seq")]

    def redrive(self, job_id: str) -> Job:
        with self._mu:
            conn = self._connection()
            with conn.transaction():
                now = self._now(conn)
                self._reap(conn, now)
                row = conn.execute(
                    self._q(
                        "UPDATE {jobs} SET state = 'pending', attempts = 0, not_before = %(now)s, updated_at = now() "
                        "WHERE job_id = %(job_id)s AND state = 'dead' RETURNING *"
                    ),
                    {"now": now, "job_id": job_id},
                ).fetchone()
                if row is None:
                    other = conn.execute(self._q("SELECT state FROM {jobs} WHERE job_id = %s"), (job_id,)).fetchone()
                    if other is None:
                        raise UnknownJob(job_id)
                    raise ValueError(f"job {job_id} is {other['state']}, only dead jobs can be redriven")
        return _row_to_job(row)  # last_error kept for the record

    def stats(self) -> QueueStats:
        with self._mu:
            conn = self._connection()
            with conn.transaction():
                now = self._now(conn)
                self._reap(conn, now)
                row = conn.execute(
                    self._q(
                        """
                        SELECT count(*) FILTER (WHERE state = 'pending' AND not_before <= %(now)s) AS pending,
                               count(*) FILTER (WHERE state = 'pending' AND not_before >  %(now)s) AS scheduled,
                               count(*) FILTER (WHERE state = 'leased') AS leased,
                               count(*) FILTER (WHERE state = 'done')   AS done,
                               count(*) FILTER (WHERE state = 'dead')   AS dead
                          FROM {jobs}
                        """
                    ),
                    {"now": now},
                ).fetchone()
        return QueueStats(**{k: int(v) for k, v in row.items()})
