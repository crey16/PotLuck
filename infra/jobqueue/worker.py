"""Worker: claim -> (skip if already valid) -> solve -> validate+store -> ack.

See the lifecycle diagram in DESIGN.md. A worker holds at most ONE lease:
a 100%-vs-100% solve peaks near 11.2 GB and saturates ~10 cores, so
concurrency comes from more workers (pods/machines), not threads.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Optional

from infra.jobqueue.clock import Clock
from infra.jobqueue.queue import Lease, Queue
from infra.jobqueue.results import ResultStore
from infra.jobqueue.solver import SolverRunner


class Worker:
    def __init__(
        self,
        worker_id: str,
        queue: Queue,
        runner: SolverRunner,
        store: ResultStore,
        clock: Clock,
        scratch_root: Path,
        heartbeat_interval_s: float = 30.0,
        solve_timeout_s: Optional[float] = None,
    ) -> None:
        self.worker_id = worker_id
        self.queue = queue
        self.runner = runner
        self.store = store
        self.clock = clock
        self.scratch_root = Path(scratch_root)
        self.heartbeat_interval_s = heartbeat_interval_s
        self.solve_timeout_s = solve_timeout_s

    def run_once(self) -> bool:
        """Process at most one job. Returns False if nothing was claimable.

        Outcomes: valid result stored then acked; or nacked with the error.
        Never acks on exit status alone. If the store already holds a valid
        output for the job's key, ack it without running the solver.
        An exception that escapes (a simulated SIGKILL in tests) leaves the
        lease to expire -- that is the crash-recovery path, not a bug.
        """
        raise NotImplementedError(
            "TODO(human): claim; store.get -> ack fast path; else run in a fresh scratch dir with heartbeats; put; ack/nack"
        )

    def run_forever(self, stop: threading.Event, idle_sleep_s: float = 5.0) -> None:
        """Loop run_once until ``stop`` is set (SIGTERM handler sets it).

        On stop: finish or abandon the current job, but never ack without a stored result.
        """
        raise NotImplementedError("TODO(human): loop; back off (with jitter) when the queue is empty")

    def _heartbeat_loop(self, lease: Lease, stop: threading.Event) -> None:
        """Extend ``lease`` every heartbeat_interval_s until ``stop``.

        On LeaseLost: the job belongs to someone else now -- stop heartbeating
        and make sure this worker does not ack.
        """
        raise NotImplementedError("TODO(human): background thread; record LeaseLost for run_once to see")
