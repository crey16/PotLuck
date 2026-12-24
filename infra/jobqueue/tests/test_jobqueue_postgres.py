"""Postgres-only behaviour: many connections racing for jobs, and the
database (not the worker) as the clock. Skips without JOBQUEUE_TEST_DSN."""

from __future__ import annotations

import threading

import pytest

from infra.jobqueue.queue import JobState, RetryPolicy
from infra.jobqueue.results import ResultRecord
from infra.jobqueue.tests.conftest import PG_DSN
from infra.jobqueue.tests.fakes import make_spec

FLOPS = [f"{r}c{s}d2h" for r in "3456789TJQKA" for s in "3456789TJQKA" if r != s][:80]


def _pg(pg_schemas, schema=None, **kw):
    from infra.jobqueue.postgres import PostgresQueue

    new_schema, opened = pg_schemas
    q = PostgresQueue(PG_DSN, schema=schema or new_schema(), **kw)
    opened.append(q)
    return q


def test_skip_locked_never_hands_one_job_to_two_connections(pg_schemas):
    first = _pg(pg_schemas, visibility_timeout_s=600)
    first.enqueue_many([make_spec(flop=f) for f in FLOPS])
    claimed: list[str] = []
    mu = threading.Lock()

    def drain(i):
        q = _pg(pg_schemas, schema=first.schema, visibility_timeout_s=600)  # own connection
        while (lease := q.claim(f"w{i}")) is not None:
            with mu:
                claimed.append(lease.job.job_id)
            q.ack(lease, ResultRecord(lease.job.key, "0" * 64, 1, "x"))

    threads = [threading.Thread(target=drain, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(claimed) == len(set(claimed)) == len(FLOPS)
    assert first.stats().done == len(FLOPS)


def test_database_clock_drives_leases_when_no_clock_is_injected(pg_schemas):
    q = _pg(pg_schemas, visibility_timeout_s=60, retry=RetryPolicy(max_attempts=2))
    spec = make_spec()
    res = q.enqueue(spec)
    lease = q.claim("w1")
    assert lease is not None
    assert q.claim("w2") is None
    lease = q.heartbeat(lease)
    q.ack(lease, ResultRecord(lease.job.key, "0" * 64, 1, "x"))
    assert q.get(res.job_id).state is JobState.DONE


def test_concurrent_enqueue_of_the_same_plan_creates_each_job_once(pg_schemas):
    first = _pg(pg_schemas)
    specs = [make_spec(flop=f) for f in FLOPS[:30]]

    def enqueue():
        _pg(pg_schemas, schema=first.schema).enqueue_many(specs)

    threads = [threading.Thread(target=enqueue) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert first.stats().total == 30


def test_schema_creation_is_idempotent_and_survives_racing_workers(pg_schemas):
    new_schema, _ = pg_schemas
    name = new_schema()
    errors: list[BaseException] = []

    def start():
        try:
            _pg(pg_schemas, schema=name)
        except BaseException as exc:  # pragma: no cover - the failure being tested for
            errors.append(exc)

    threads = [threading.Thread(target=start) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []


def test_unsafe_schema_names_are_refused():
    from infra.jobqueue.postgres import PostgresQueue

    with pytest.raises(ValueError):
        PostgresQueue("postgresql://unused", schema='x"; DROP TABLE y; --', create_schema=False)
