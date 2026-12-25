"""The solver as a black box behind an interface, so tests can fake it.

``root-ev`` CLI (solver/src/bin/root-ev.rs; this issue never edits it)::

    root-ev <flop> <out_dir> <ranges.json>

* reads ``oop``, ``ip``, ``pot``, ``stack`` from ranges.json (a subgame config)
* writes ``<out_dir>/<flop>.ev.json`` -- non-atomically, with no fsync
* logs ``[flop] solved: exploitability X (Y% pot) in Ns`` and ``[flop] wrote ...``
  to stderr; exit 0 on success, 2 on usage error, 101 on any panic (``expect``)
* ~11.2 GB peak RSS and ~10 saturated cores for a 100%-vs-100% solve (docs/14)
* parallel inside one solve via rayon; the thread count comes from the
  ``RAYON_NUM_THREADS`` environment variable, read once at start-up

Thread count (issue #4): the runner sets ``RAYON_NUM_THREADS`` in the CHILD's
environment only. It is never a solver flag and never part of the JobSpec,
because the output is bitwise independent of it and either would change
idempotency keys (PARALLELISM.md, "Alternatives"). The runner also reports
the child's peak RSS, so the ~11.2 GB figure can finally be measured.

The runner's only job is to produce bytes in a private scratch directory. It
never writes to the result store and never decides success: a zero exit with a
truncated file is still a failure, which the result store's validation catches.
"""

from __future__ import annotations

import json
import os
import platform
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Protocol

from infra.jobqueue.spec import JobSpec

LOG_TAIL_CHARS = 4000


@dataclass(frozen=True)
class SolverRun:
    exit_code: int
    output: Optional[bytes]  # contents of <workdir>/<flop>.ev.json if it exists, else None
    log: str                 # combined stdout+stderr (tail is enough for last_error)
    seconds: float
    timed_out: bool = False
    peak_rss_bytes: Optional[int] = None  # child's peak resident memory, when known
    threads: Optional[int] = None         # RAYON_NUM_THREADS the runner set, None = inherited


class SolverRunner(Protocol):
    def run(self, spec: JobSpec, workdir: Path, timeout_s: Optional[float] = None) -> SolverRun:
        """Run one solve into ``workdir`` (empty, private to this attempt)."""
        ...


def maxrss_bytes(raw: int, system: Optional[str] = None) -> Optional[int]:
    """``ru_maxrss`` -> bytes. macOS reports bytes, Linux reports KiB."""
    if not raw or raw <= 0:
        return None
    system = system or platform.system()
    return int(raw) if system == "Darwin" else int(raw) * 1024


def _tail_file(path: Path) -> str:
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            # bytes, not chars: read a little extra so multi-byte UTF-8 survives
            f.seek(max(0, size - LOG_TAIL_CHARS * 4))
            data = f.read()
    except OSError:
        return ""
    return data.decode("utf-8", "replace")[-LOG_TAIL_CHARS:]


class RootEvSubprocessRunner:
    """Shells out to the real ``root-ev`` binary. Glue only -- no queue logic.

    ``threads``: if set, the child runs with ``RAYON_NUM_THREADS=<threads>``
    (overriding any value the worker inherited). If None, the child inherits
    the worker's environment unchanged, as before issue #4.
    """

    def __init__(self, binary: Path, threads: Optional[int] = None) -> None:
        if threads is not None and (isinstance(threads, bool) or not isinstance(threads, int) or threads < 1):
            raise ValueError(f"threads must be a whole number >= 1, got {threads!r}")
        self.binary = Path(binary)
        self.threads = threads

    def _env(self) -> Optional[dict]:
        if self.threads is None:
            return None  # inherit
        return {**os.environ, "RAYON_NUM_THREADS": str(self.threads)}

    def run(self, spec: JobSpec, workdir: Path, timeout_s: Optional[float] = None) -> SolverRun:
        workdir = Path(workdir)
        workdir.mkdir(parents=True, exist_ok=True)
        cfg = workdir / f"{spec.subgame}.json"
        cfg.write_text(json.dumps(dict(spec.config), sort_keys=True))
        out_dir = workdir / "out"
        # The log goes to a file, not a pipe: nothing has to drain it while we
        # wait, so a chatty solver can never block on a full pipe.
        log_path = workdir / "solver.log"
        t0 = time.monotonic()
        with open(log_path, "wb") as log_f:
            proc = subprocess.Popen(
                [str(self.binary), spec.flop, str(out_dir), str(cfg)],
                stdin=subprocess.DEVNULL,
                stdout=log_f,
                stderr=subprocess.STDOUT,
                env=self._env(),
            )
            # os.wait4 reaps the child AND returns its resource usage, which
            # is the only portable way to get a finished child's peak RSS.
            # It runs in a thread so the timeout can still kill the child.
            # Only that thread ever reaps the child. The timeout path signals
            # with os.kill, never Popen.kill/poll: poll() can reap a child that
            # exits at that instant and steal it from wait4 (PR #64 review).
            reaped: dict = {}

            def reap() -> None:
                try:
                    _, status, usage = os.wait4(proc.pid, 0)
                except ChildProcessError:  # reaped elsewhere; status unknown
                    return
                reaped["status"], reaped["usage"] = status, usage

            waiter = threading.Thread(target=reap, name=f"reap-{proc.pid}", daemon=True)
            waiter.start()
            waiter.join(timeout_s)
            timed_out = waiter.is_alive()
            if timed_out:
                # The child cannot have been reaped while the waiter is alive,
                # so its pid cannot have been reused: os.kill hits the child.
                try:
                    os.kill(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass  # exited just now; the waiter reaps it
                waiter.join()
            # Tell Popen the child is reaped, so it never waits on a reused pid.
            status_known = "status" in reaped
            proc.returncode = os.waitstatus_to_exitcode(reaped["status"]) if status_known else -1
        seconds = time.monotonic() - t0
        peak = maxrss_bytes(reaped["usage"].ru_maxrss) if status_known else None
        log = _tail_file(log_path)
        if not status_known:
            log = (log + "\n[runner] child was reaped elsewhere; exit status unknown")[-LOG_TAIL_CHARS:]
        if timed_out:
            return SolverRun(
                exit_code=-1, output=None, log=log, seconds=seconds, timed_out=True,
                peak_rss_bytes=peak, threads=self.threads,
            )
        out_file = out_dir / f"{spec.flop}.ev.json"
        return SolverRun(
            exit_code=proc.returncode,
            output=out_file.read_bytes() if out_file.exists() else None,
            # root-ev prints one line per iteration when verbose; keep the tail.
            log=log,
            seconds=seconds,
            peak_rss_bytes=peak,
            threads=self.threads,
        )
