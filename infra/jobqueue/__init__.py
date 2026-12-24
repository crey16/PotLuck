"""Distributed job queue for the offline postflop precompute (issue #3).

One job = one ``root-ev`` solve of one (subgame, flop) pair. See DESIGN.md.

Built with AI coding agents (see EXPLAINER.md). Backends: ``InMemoryQueue``
(reference, single process) and ``PostgresQueue`` in ``postgres.py``
(production, imported lazily so this package needs no database driver).
CLI: ``python -m infra.jobqueue --help``.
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
