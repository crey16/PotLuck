"""Worker: claim -> (skip if already valid) -> solve -> validate+store -> ack.

See the lifecycle diagram in DESIGN.md. A worker holds at most ONE lease and
runs one solve at a time. Concurrency comes from running several worker
processes: ``work`` starts one by default (its solve uses every core), and
``work --workers auto`` starts as many as the machine's RAM allows (about
11.2 GB per full-range solve), each solve with ``cores / workers`` threads
through ``RAYON_NUM_THREADS`` (issue #4, PARALLELISM.md; the measurement that
picked the default is in solver/PROFILING.md §8). More machines or pods
still add capacity on top of that.

Ordering rule: WRITE DURABLY, THEN ACK. Acking first could lose a result if
the process died before the write; writing first can at worst redo one solve,
which the idempotent result store makes harmless.
"""

from __future__ import annotations

import logging
import random
import shutil
import threading
from pathlib import Path
from typing import Any, Mapping, Optional

from infra.jobqueue.clock import Clock
from infra.jobqueue.queue import Lease, LeaseLost, Queue
from infra.jobqueue.results import InvalidOutput, ResultStore
from infra.jobqueue.solver import SolverRunner

log = logging.getLogger(__name__)

ERROR_TAIL_CHARS = 1500  # last_error is the log tail, short but never empty


def _tail(text: str) -> str:
    text = (text or "").strip()
    return text[-ERROR_TAIL_CHARS:] if text else "(no solver output)"


class _Heartbeat:
    """Background thread that keeps one lease alive.

    Holds the CURRENT lease (each heartbeat returns a new ``Lease`` with a
    later expiry, same token). If the queue says the lease is lost, it stops
    and remembers that, so the worker does not pretend it still owns the job.
    Always stopped in a ``finally`` -- a forgotten heartbeat thread would keep
    extending a lease on a job nobody is working on.
    """

    def __init__(self, queue: Queue, lease: Lease, interval_s: float) -> None:
        self.queue = queue
        self.interval_s = interval_s
        self._lease = lease
        self._mu = threading.Lock()
        self._stop = threading.Event()
        self.lost: Optional[str] = None
        self._thread = threading.Thread(target=self._loop, name=f"heartbeat-{lease.job.job_id[:8]}", daemon=True)

    @property
    def lease(self) -> Lease:
        with self._mu:
            return self._lease

    def start(self) -> "_Heartbeat":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join()

    def _loop(self) -> None:
        while not self._stop.wait(self.interval_s):
            try:
                new = self.queue.heartbeat(self.lease)
            except LeaseLost as exc:
                self.lost = str(exc)
                log.warning("lost lease while solving: %s", exc)
                return
            except Exception as exc:  # DB blip: keep trying until the lease actually runs out
                log.warning("heartbeat failed (will retry): %s", exc)
                continue
            with self._mu:
                self._lease = new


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
        provenance: Optional[Mapping[str, Any]] = None,
    ) -> None:
        self.worker_id = worker_id
        self.queue = queue
        self.runner = runner
        self.store = store
        self.clock = clock
        self.scratch_root = Path(scratch_root)
        self.heartbeat_interval_s = heartbeat_interval_s
        self.solve_timeout_s = solve_timeout_s
        # Informational metadata recorded beside each output (e.g. the binary's
        # sha256 and the host). Never affects validity.
        self.provenance = dict(provenance or {})

    def run_once(self) -> bool:
        """Process at most one job. Returns False if nothing was claimable.

        Outcomes: valid result stored then acked; or nacked with the error.
        Never acks on exit status alone. If the store already holds a valid
        output for the job's key, ack it without running the solver.
        An exception that escapes (a simulated SIGKILL in tests) leaves the
        lease to expire -- that is the crash-recovery path, not a bug.
        """
        lease = self.queue.claim(self.worker_id)
        if lease is None:
            return False
        spec = lease.job.spec
        label = f"{spec.subgame}/{spec.flop} (job {lease.job.job_id[:8]}, attempt {lease.job.attempts})"

        # Fast path: a valid output already exists (an earlier holder stored it
        # and died before acking, or the batch was re-planned into a new queue).
        existing = self.store.get(spec)
        if existing is not None:
            log.info("%s: valid output already stored, acking without solving", label)
            self._ack(lease, existing, label)
            return True

        scratch = self.scratch_root / f"{lease.job.job_id}-{lease.token[:8]}"
        shutil.rmtree(scratch, ignore_errors=True)
        scratch.mkdir(parents=True)
        hb = _Heartbeat(self.queue, lease, self.heartbeat_interval_s).start()
        try:
            error = None
            try:
                run = self.runner.run(spec, scratch, self.solve_timeout_s)
            except Exception as exc:  # e.g. the binary is missing; NOT SimulatedCrash/SIGKILL
                run, error = None, f"solver could not run: {exc!r}"
            if run is not None:
                if run.timed_out:
                    error = f"timed out after {run.seconds:.0f}s: {_tail(run.log)}"
                elif run.exit_code != 0:
                    error = f"solver exit {run.exit_code}: {_tail(run.log)}"
                elif run.output is None:
                    error = f"solver exit 0 but wrote no output file: {_tail(run.log)}"

            if error is None:
                try:
                    record = self.store.put(spec, run.output, provenance=self._provenance_for(run) or None)
                except InvalidOutput as exc:
                    error = f"solver exit 0 but output is invalid: {exc}"
                except OSError as exc:  # disk full, permissions
                    error = f"could not store output: {exc!r}"
                else:
                    hb.stop()
                    log.info("%s: stored %s (%d bytes) in %.0fs", label, record.path, record.size, run.seconds)
                    self._ack(hb.lease, record, label)
                    return True

            hb.stop()
            log.warning("%s: failed: %s", label, error.splitlines()[0])
            try:
                job = self.queue.nack(hb.lease, error)
                log.info("%s: now %s", label, job.state.value)
            except LeaseLost:
                log.warning("%s: lease lost before nack; the new holder owns the job", label)
            return True
        finally:
            hb.stop()
            shutil.rmtree(scratch, ignore_errors=True)

    def _provenance_for(self, run) -> dict:
        """Static provenance plus what this solve measured (issue #4): the
        thread count it ran with, its peak memory and its wall time.
        Informational only -- never part of the key, never affects validity."""
        prov = dict(self.provenance)
        for name, value in (
            ("threads", getattr(run, "threads", None)),
            ("peak_rss_bytes", getattr(run, "peak_rss_bytes", None)),
            ("solve_seconds", round(run.seconds, 3) if run.seconds is not None else None),
        ):
            if value is not None:
                prov[name] = value
        return prov

    def _ack(self, lease: Lease, record, label: str) -> None:
        try:
            self.queue.ack(lease, record)
        except LeaseLost:
            # Strict ack policy (DESIGN.md open question 8): a superseded lease
            # may not ack. Nothing is lost: the output is already durable, and
            # whoever holds the job now will find it and fast-ack.
            log.warning("%s: lease lost before ack; output is stored, the new holder will ack it", label)

    def run_forever(
        self,
        stop: threading.Event,
        idle_sleep_s: float = 5.0,
        until_drained: bool = False,
        rng: Optional[random.Random] = None,
    ) -> None:
        """Loop run_once until ``stop`` is set (the SIGTERM handler sets it).

        ``stop`` is checked between jobs. A solve in progress is not
        interrupted: on Kubernetes the pod's grace period then ends it with
        SIGKILL, which is exactly the crash path (lease expires, job retried).
        Never ack without a stored result.

        Empty queue: sleep ``idle_sleep_s`` x a random factor in [0.5, 1.5], so
        a pool of idle workers does not poll in lockstep. ``until_drained``
        returns once nothing is pending, scheduled or leased.

        Queue errors (database unreachable) are logged and retried after the
        idle sleep rather than killing the worker.
        """
        r = rng or random.Random()
        while not stop.is_set():
            try:
                worked = self.run_once()
            except Exception:
                log.exception("worker %s: run_once failed; backing off", self.worker_id)
                worked = False
            if worked:
                continue
            if until_drained:
                try:
                    s = self.queue.stats()
                    if s.pending + s.scheduled + s.leased == 0:
                        log.info("worker %s: queue drained, exiting", self.worker_id)
                        return
                except Exception:
                    log.exception("worker %s: stats failed", self.worker_id)
            stop.wait(idle_sleep_s * r.uniform(0.5, 1.5))
