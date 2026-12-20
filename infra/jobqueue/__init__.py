"""Distributed job queue for the offline postflop precompute (issue #3).

One job = one ``root-ev`` solve of one (subgame, flop) pair. See DESIGN.md.

This package is SCAFFOLDING. Types and protocols are real; every behaviour
body raises ``NotImplementedError("TODO(human): ...")``. The implementation
is human-written by design (the issue is labelled ``human-written``).
"""

from infra.jobqueue.spec import JobSpec, idempotency_key
from infra.jobqueue.queue import (
    EnqueueResult,
    InMemoryQueue,
    Job,
    JobState,
    Lease,
    LeaseLost,
    Queue,
    QueueStats,
    RetryPolicy,
)
from infra.jobqueue.results import (
    FilesystemResultStore,
    InvalidOutput,
    ResultRecord,
    ResultStore,
    validate_root_ev_output,
)
from infra.jobqueue.solver import RootEvSubprocessRunner, SolverRun, SolverRunner
from infra.jobqueue.worker import Worker
from infra.jobqueue.plan import plan_jobs
from infra.jobqueue.clock import Clock, SystemClock

__all__ = [
    "Clock",
    "EnqueueResult",
    "FilesystemResultStore",
    "InMemoryQueue",
    "InvalidOutput",
    "Job",
    "JobSpec",
    "JobState",
    "Lease",
    "LeaseLost",
    "Queue",
    "QueueStats",
    "ResultRecord",
    "ResultStore",
    "RetryPolicy",
    "RootEvSubprocessRunner",
    "SolverRun",
    "SolverRunner",
    "SystemClock",
    "Worker",
    "idempotency_key",
    "plan_jobs",
    "validate_root_ev_output",
]
