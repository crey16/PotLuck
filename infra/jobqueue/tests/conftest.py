"""Shared fixtures.

``queue_factory`` runs the whole contract suite (and every worker test that
uses the ``queue`` fixture) against each backend:

* ``memory``   -- always.
* ``postgres`` -- only when ``JOBQUEUE_TEST_DSN`` points at a THROWAWAY
  Postgres; otherwise those cases skip, so the in-memory suite runs anywhere.
  Each test gets its own schema, dropped afterwards. Never point this at a
  database you care about (and never at the production Supabase project).

  docker run -d --rm --name jobqueue-test-pg -e POSTGRES_PASSWORD=jqtest \\
      -e POSTGRES_USER=jq -e POSTGRES_DB=jq -p 127.0.0.1:55444:5432 postgres:16-alpine
  JOBQUEUE_TEST_DSN=postgresql://jq:jqtest@127.0.0.1:55444/jq \\
      .venv/bin/python -m pytest infra/jobqueue -q
"""

from __future__ import annotations

import os
import uuid

import pytest

from infra.jobqueue.queue import InMemoryQueue, RetryPolicy
from infra.jobqueue.results import FilesystemResultStore
from infra.jobqueue.tests.fakes import FakeClock, FakeSolver

VISIBILITY_S = 120.0
RETRY = RetryPolicy(max_attempts=3, base_delay_s=30.0, multiplier=2.0, max_delay_s=900.0, jitter=0.0)

PG_DSN = os.environ.get("JOBQUEUE_TEST_DSN")


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def pg_schemas():
    """Creates a fresh schema name per call; drops them all at teardown."""
    if not PG_DSN:
        pytest.skip("JOBQUEUE_TEST_DSN not set (no throwaway Postgres to test against)")
    psycopg = pytest.importorskip("psycopg")
    try:
        psycopg.connect(PG_DSN, connect_timeout=3).close()
    except psycopg.OperationalError as exc:
        pytest.skip(f"JOBQUEUE_TEST_DSN unreachable: {exc}")
    made: list[str] = []
    opened: list = []

    def new_schema() -> str:
        name = f"jq_test_{uuid.uuid4().hex[:12]}"
        made.append(name)
        return name

    yield new_schema, opened
    for q in opened:
        q.close()
    with psycopg.connect(PG_DSN, autocommit=True) as conn:
        for name in made:
            conn.execute(f'DROP SCHEMA IF EXISTS "{name}" CASCADE')


@pytest.fixture(params=["memory", "postgres"])
def queue_factory(request, clock):
    def make(visibility_timeout_s: float = VISIBILITY_S, retry: RetryPolicy = RETRY):
        if request.param == "memory":
            return InMemoryQueue(clock=clock, visibility_timeout_s=visibility_timeout_s, retry=retry)
        if request.param == "postgres":
            from infra.jobqueue.postgres import PostgresQueue

            new_schema, opened = request.getfixturevalue("pg_schemas")
            q = PostgresQueue(
                PG_DSN, schema=new_schema(), clock=clock, visibility_timeout_s=visibility_timeout_s, retry=retry
            )
            opened.append(q)
            return q
        raise AssertionError(f"no backend {request.param!r}")

    return make


@pytest.fixture
def queue(queue_factory):
    return queue_factory()


@pytest.fixture
def store(tmp_path):
    return FilesystemResultStore(tmp_path / "ev-out")


@pytest.fixture
def solver() -> FakeSolver:
    return FakeSolver()
