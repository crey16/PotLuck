"""Shared fixtures.

``queue_factory`` is the seam for a second backend: parametrize it over
``["memory", "postgres"]`` once a real backend exists, and the whole contract
suite runs against both.
"""

from __future__ import annotations

import pytest

from infra.jobqueue.queue import InMemoryQueue, RetryPolicy
from infra.jobqueue.results import FilesystemResultStore
from infra.jobqueue.tests.fakes import FakeClock, FakeSolver

VISIBILITY_S = 120.0
RETRY = RetryPolicy(max_attempts=3, base_delay_s=30.0, multiplier=2.0, max_delay_s=900.0, jitter=0.0)


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture(params=["memory"])
def queue_factory(request, clock):
    def make(visibility_timeout_s: float = VISIBILITY_S, retry: RetryPolicy = RETRY):
        if request.param == "memory":
            return InMemoryQueue(clock=clock, visibility_timeout_s=visibility_timeout_s, retry=retry)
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
