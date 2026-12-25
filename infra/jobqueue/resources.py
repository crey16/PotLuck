"""How much this machine can solve at once (issue #4).

Two halves:

* **Readers** (``total_memory_bytes``, ``usable_cores``): what the machine
  has. Each takes its sources as arguments, so tests feed strings and never
  depend on the box they run on. Environment overrides (``JOBQUEUE_RAM_BYTES``,
  ``JOBQUEUE_CORES``) win over detection.
* **The decision** (``plan_concurrency``): one pure function from
  (RAM, cores, per-solve size, reserve, requested workers/threads) to
  ``workers x threads``. See PARALLELISM.md for why it is this formula.

Units: bytes internally, GiB (2^30 bytes) in everything a person reads.
"""

from __future__ import annotations

import os
import platform
import subprocess
from dataclasses import dataclass
from typing import Callable, Mapping, Optional, Tuple, Union

GIB = 1024**3
# Peak RSS of one 100%-vs-100% root-ev solve, from run-subgames.sh / docs/14.
# Not yet re-measured; the worker now records peak RSS per output so it can be.
DEFAULT_SOLVE_BYTES = int(11.2 * GIB)
# Left for macOS / Linux and everything else running on the machine. 4 solves
# x 11.2 GiB on a 48 GiB Mac would leave ~3 GiB and risk swap; 8 GiB keeps
# that Mac at 3.
DEFAULT_RESERVE_BYTES = 8 * GIB
# cgroup v1 reports "no limit" as a number near 2^63; anything this large is
# not a real limit.
_CGROUP_UNLIMITED = 2**60

CGROUP_ROOT = "/sys/fs/cgroup"
CGROUP_V2_MAX = CGROUP_ROOT + "/memory.max"
PROC_SELF_CGROUP = "/proc/self/cgroup"
CGROUP_V1_LIMIT = "/sys/fs/cgroup/memory/memory.limit_in_bytes"
PROC_MEMINFO = "/proc/meminfo"


def gib(n_bytes: float) -> str:
    return f"{n_bytes / GIB:.1f} GiB"


# --- parsers -------------------------------------------------------------------


def _positive_int(text: Optional[str]) -> Optional[int]:
    try:
        v = int((text or "").strip())
    except ValueError:
        return None
    return v if v > 0 else None


def parse_sysctl_memsize(text: Optional[str]) -> Optional[int]:
    """``sysctl -n hw.memsize`` output -> bytes."""
    return _positive_int(text)


def parse_meminfo(text: Optional[str]) -> Optional[int]:
    """``/proc/meminfo`` -> MemTotal in bytes (the file reports kB = KiB)."""
    for line in (text or "").splitlines():
        if line.startswith("MemTotal:"):
            parts = line.split()
            if len(parts) >= 2:
                kib = _positive_int(parts[1])
                return kib * 1024 if kib else None
    return None


def parse_cgroup_memory_max(text: Optional[str]) -> Optional[int]:
    """cgroup ``memory.max`` (v2) or ``memory.limit_in_bytes`` (v1) -> bytes,
    or None for "no limit"."""
    v = _positive_int(text)
    if v is None or v >= _CGROUP_UNLIMITED:
        return None
    return v


def cgroup_v2_memory_max_paths(proc_self_cgroup: Optional[str]) -> list[str]:
    """Every cgroup v2 ``memory.max`` that can limit this process: its own
    cgroup (the ``0::<path>`` line of /proc/self/cgroup) and each ancestor up
    to the root, leaf first.

    Inside a container's cgroup namespace the own path is ``/`` and this is
    just the root file. On a bare Linux host a limit is usually set on a
    systemd slice or service *above* the process, which the root file does
    not show, so the whole path is read and the tightest limit wins.
    """
    own = None
    for line in (proc_self_cgroup or "").splitlines():
        if line.startswith("0::"):
            own = line[3:].strip()
            break
    parts = [p for p in (own or "").split("/") if p and p not in (".", "..")]
    paths = [f"{CGROUP_ROOT}/{'/'.join(parts[:i])}/memory.max" for i in range(len(parts), 0, -1)]
    return paths + [CGROUP_V2_MAX]


# --- readers -------------------------------------------------------------------


def _read_text(path: str) -> Optional[str]:
    try:
        with open(path) as f:
            return f.read()
    except OSError:
        return None


def _sysctl_memsize() -> Optional[str]:
    try:
        return subprocess.run(
            ["sysctl", "-n", "hw.memsize"], capture_output=True, text=True, timeout=5, check=True
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None


def _env_positive_int(env: Mapping[str, str], name: str) -> Optional[int]:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return None
    v = _positive_int(raw)
    if v is None:
        raise ValueError(f"{name}={raw!r} must be a positive whole number")
    return v


def total_memory_bytes(
    env: Mapping[str, str] = os.environ,
    system: Optional[str] = None,
    read: Callable[[str], Optional[str]] = _read_text,
    sysctl: Callable[[], Optional[str]] = _sysctl_memsize,
) -> Optional[int]:
    """RAM this process may use, in bytes, or None if it cannot be read.

    ``JOBQUEUE_RAM_BYTES`` wins. On Linux the answer is the SMALLEST of the
    machine's MemTotal and any cgroup limit (a container or Kubernetes pod
    sees the whole host in /proc/meminfo, but is killed at its cgroup limit).
    On macOS it is ``hw.memsize``.
    """
    override = _env_positive_int(env, "JOBQUEUE_RAM_BYTES")
    if override is not None:
        return override
    system = system or platform.system()
    if system == "Darwin":
        return parse_sysctl_memsize(sysctl())
    if system == "Linux":
        found = [
            parse_meminfo(read(PROC_MEMINFO)),
            parse_cgroup_memory_max(read(CGROUP_V1_LIMIT)),
            *(parse_cgroup_memory_max(read(p)) for p in cgroup_v2_memory_max_paths(read(PROC_SELF_CGROUP))),
        ]
        found = [v for v in found if v]
        return min(found) if found else None
    return None


def _default_affinity():
    return os.sched_getaffinity(0) if hasattr(os, "sched_getaffinity") else None


def usable_cores(
    env: Mapping[str, str] = os.environ,
    affinity: Optional[Callable[[], object]] = _default_affinity,
    cpu_count: Callable[[], Optional[int]] = os.cpu_count,
) -> int:
    """Cores this process may run on. ``JOBQUEUE_CORES`` wins; then the CPU
    affinity set (Linux, honours ``taskset`` / container CPU sets); then
    ``os.cpu_count()``; then 1."""
    override = _env_positive_int(env, "JOBQUEUE_CORES")
    if override is not None:
        return override
    if affinity is not None:
        s = affinity()
        if s:
            return len(s)
    return cpu_count() or 1


# --- the decision -----------------------------------------------------------------


class OverCap(ValueError):
    """More workers were requested than the machine's RAM allows."""


@dataclass(frozen=True)
class Concurrency:
    workers: int
    threads: int  # RAYON_NUM_THREADS for each solve
    cap: int      # the most workers RAM allows
    ram_bytes: Optional[int]
    cores: int
    solve_bytes: int
    reserve_bytes: int
    reasons: Tuple[str, ...] = ()

    def summary(self) -> str:
        ram = f"RAM {gib(self.ram_bytes)}" if self.ram_bytes else "RAM unknown"
        if self.workers < self.cap:
            # Fewer workers than RAM allows (the default is 1, PROFILING.md §8):
            # the RAM formula is the ceiling, not the decision, so say so.
            return (
                f"concurrency: {self.workers} workers x {self.threads} threads; "
                f"RAM would allow up to {self.cap} "
                f"(({ram} - reserve {gib(self.reserve_bytes)}) / {gib(self.solve_bytes)} per solve, "
                f"--workers auto); {self.cores} cores"
            )
        return (
            f"concurrency: {self.workers} workers x {self.threads} threads "
            f"({ram} - reserve {gib(self.reserve_bytes)}) / {gib(self.solve_bytes)} per solve; "
            f"{self.cores} cores"
        )


def _check_positive_int(name: str, v) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or v < 1:
        raise ValueError(f"{name} must be a whole number >= 1, got {v!r}")
    return v


def plan_concurrency(
    ram_bytes: Optional[int],
    cores: int,
    solve_bytes: int = DEFAULT_SOLVE_BYTES,
    reserve_bytes: int = DEFAULT_RESERVE_BYTES,
    workers: Union[str, int] = "auto",
    threads: Optional[int] = None,
) -> Concurrency:
    """How many solves to run at once, and how many threads each gets.

        cap     = max(1, floor((ram - reserve) / solve))     # RAM unknown -> 1
        workers = cap if workers == "auto" else workers       # more than cap -> OverCap
        threads = threads or max(1, cores // workers)
    """
    _check_positive_int("cores", cores)
    if not isinstance(solve_bytes, (int, float)) or solve_bytes <= 0:
        raise ValueError(f"per-solve size must be positive, got {solve_bytes!r}")
    if not isinstance(reserve_bytes, (int, float)) or reserve_bytes < 0:
        raise ValueError(f"reserve must be zero or more, got {reserve_bytes!r}")
    if workers != "auto":
        _check_positive_int("workers", workers)
    if threads is not None:
        _check_positive_int("threads", threads)

    reasons: list[str] = []
    if ram_bytes is None:
        cap = 1
        reasons.append("RAM unknown: running 1 solve at a time (set JOBQUEUE_RAM_BYTES to override)")
    else:
        cap = max(1, int((ram_bytes - reserve_bytes) // solve_bytes))
        if ram_bytes < solve_bytes:
            reasons.append(
                f"RAM {gib(ram_bytes)} is smaller than one solve ({gib(solve_bytes)}): it will swap and be slow"
            )
        elif ram_bytes - reserve_bytes < solve_bytes:
            reasons.append(f"one solve fits only by eating into the {gib(reserve_bytes)} reserve")

    if workers == "auto":
        n = cap
    else:
        n = workers
        if n > cap:
            if ram_bytes is None:
                raise OverCap(
                    f"--workers {n} requested but RAM could not be detected, so at most 1 is allowed. "
                    "Set JOBQUEUE_RAM_BYTES to this machine's RAM in bytes to allow more."
                )
            raise OverCap(
                f"--workers {n} requested but this machine allows at most {cap}: "
                f"(RAM {gib(ram_bytes)} - reserve {gib(reserve_bytes)}) / {gib(solve_bytes)} per solve "
                f"= {cap}. Running more would swap. Use --workers auto, or change the sizes with "
                "--solve-gb / --reserve-gb (or JOBQUEUE_SOLVE_GB / JOBQUEUE_RESERVE_GB / JOBQUEUE_RAM_BYTES) "
                "if the workload really is smaller."
            )
    t = threads if threads is not None else max(1, cores // n)
    return Concurrency(
        workers=n,
        threads=t,
        cap=cap,
        ram_bytes=ram_bytes,
        cores=cores,
        solve_bytes=int(solve_bytes),
        reserve_bytes=int(reserve_bytes),
        reasons=tuple(reasons),
    )
