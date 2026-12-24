"""The solver as a black box behind an interface, so tests can fake it.

``root-ev`` CLI (solver/src/bin/root-ev.rs; this issue never edits it)::

    root-ev <flop> <out_dir> <ranges.json>

* reads ``oop``, ``ip``, ``pot``, ``stack`` from ranges.json (a subgame config)
* writes ``<out_dir>/<flop>.ev.json`` -- non-atomically, with no fsync
* logs ``[flop] solved: exploitability X (Y% pot) in Ns`` and ``[flop] wrote ...``
  to stderr; exit 0 on success, 2 on usage error, 101 on any panic (``expect``)
* ~11.2 GB peak RSS and ~10 saturated cores for a 100%-vs-100% solve (docs/14)

The runner's only job is to produce bytes in a private scratch directory. It
never writes to the result store and never decides success: a zero exit with a
truncated file is still a failure, which the result store's validation catches.
"""

from __future__ import annotations

import json
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Protocol

from infra.jobqueue.spec import JobSpec


@dataclass(frozen=True)
class SolverRun:
    exit_code: int
    output: Optional[bytes]  # contents of <workdir>/<flop>.ev.json if it exists, else None
    log: str                 # combined stdout+stderr (tail is enough for last_error)
    seconds: float
    timed_out: bool = False


class SolverRunner(Protocol):
    def run(self, spec: JobSpec, workdir: Path, timeout_s: Optional[float] = None) -> SolverRun:
        """Run one solve into ``workdir`` (empty, private to this attempt)."""
        ...


class RootEvSubprocessRunner:
    """Shells out to the real ``root-ev`` binary. Glue only -- no queue logic."""

    def __init__(self, binary: Path) -> None:
        self.binary = Path(binary)

    def run(self, spec: JobSpec, workdir: Path, timeout_s: Optional[float] = None) -> SolverRun:
        workdir = Path(workdir)
        workdir.mkdir(parents=True, exist_ok=True)
        cfg = workdir / f"{spec.subgame}.json"
        cfg.write_text(json.dumps(dict(spec.config), sort_keys=True))
        out_dir = workdir / "out"
        t0 = time.monotonic()
        try:
            proc = subprocess.run(
                [str(self.binary), spec.flop, str(out_dir), str(cfg)],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=timeout_s,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raw = exc.stdout or b""
            return SolverRun(
                exit_code=-1,
                output=None,
                log=raw.decode("utf-8", "replace")[-4000:],
                seconds=time.monotonic() - t0,
                timed_out=True,
            )
        out_file = out_dir / f"{spec.flop}.ev.json"
        return SolverRun(
            exit_code=proc.returncode,
            output=out_file.read_bytes() if out_file.exists() else None,
            # root-ev prints one line per iteration when verbose; keep the tail.
            log=proc.stdout.decode("utf-8", "replace")[-4000:],
            seconds=time.monotonic() - t0,
        )
