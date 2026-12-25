"""Queue throughput benchmark for issue #4: 1 worker x all threads against
N workers x fewer threads, through the real job queue.

    python -m infra.jobqueue.benchmark --dry-run --allow-battery   # plan only, solves nothing
    caffeinate -i python -m infra.jobqueue.benchmark                # workload A, ~15-25 min
    caffeinate -i python -m infra.jobqueue.benchmark --production   # workload B, ~1-1.5 h

Run it only in a scheduled QUIET window: on AC power, nothing else heavy
running. Timings taken on a busy machine are noise. The harness enforces
what it can:

* refuses to start on battery (``--allow-battery`` is for dry/smoke runs);
* holds a ``caffeinate -i`` assertion for its whole run (macOS), so the
  machine cannot idle-sleep mid-arm;
* before each arm, waits up to ``--load-wait`` seconds for the 1-minute load
  average to fall below ``--max-load`` (default 2.0); if it never does, the
  arm still runs but is marked CONTAMINATED and left out of the clean-only
  means. A machine whose idle load is above 2 (the owner's Mac idles at 3-5
  with Docker and desktop apps running) can pass e.g. ``--max-load 6``;
* the summary always also reports each arm's MEDIAN over every completed
  run, contaminated or not, so a run where nothing was clean still has a
  number (the 2026-12-25 run, PROFILING.md §8);
* samples load average and swap every ``--sample-interval`` seconds, and
  reads ``vm_stat`` swapouts before and after each arm.

Every run gets a FRESH ``--out`` directory and a fresh Postgres schema. The
worker acks without solving when a valid output is already stored, so
reusing either would turn later repetitions into no-ops.

Workloads (see PARALLELISM.md, "How it was measured"):

* **A** (default): ``bench-3bp`` x the 8 flops in
  ``solver/benches/fixtures/queue-bench-flops.txt``; arms 1, 2, 3, 4 workers
  with cores/workers threads each; ``--solve-gb 1`` (the fixture peaks near
  0.4 GB); 3 repetitions in rotated order.
* **B** (``--production``): ``subgames-m87f/l1-sb-bb-p50-s975.json`` x the
  first 4 flops of ``solver/flops.txt``; arms 1, 2, 3 workers at the default
  per-solve size and reserve; 1 repetition. Also the first real peak-RSS
  measurement of a production solve (from each output's provenance).

Output: ``solver/benches/results/queue-<UTC time>[-production].json`` and a
markdown table on stdout. Report numbers only from committed result files.
``--summarize FILE`` re-prints the table for an existing results file (with
this version's summary columns) without running or rewriting anything.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Sequence

from infra.jobqueue.plan import read_flops
from infra.jobqueue.resources import usable_cores
from infra.jobqueue.version import file_sha256, solver_version

REPO = Path(__file__).resolve().parents[2]
BENCHES = REPO / "solver" / "benches"
DEFAULT_BINARY = REPO / "solver" / "target" / "release" / "root-ev"
DEFAULT_RESULTS = BENCHES / "results"


# --- pure helpers -------------------------------------------------------------------


@dataclass(frozen=True)
class Arm:
    workers: int
    threads: int

    @property
    def label(self) -> str:
        return f"{self.workers}x{self.threads}"


def parse_pmset(text: Optional[str]) -> str:
    """``pmset -g batt`` -> "ac", "battery" or "unknown"."""
    text = text or ""
    if "'AC Power'" in text:
        return "ac"
    if "'Battery Power'" in text:
        return "battery"
    return "unknown"


def parse_swapusage_mib(text: Optional[str]) -> Optional[float]:
    """``sysctl vm.swapusage`` -> used swap in MiB."""
    m = re.search(r"used\s*=\s*([\d.]+)M", text or "")
    return float(m.group(1)) if m else None


def parse_vm_stat_swapouts(text: Optional[str]) -> Optional[int]:
    m = re.search(r"Swapouts:\s*(\d+)", text or "")
    return int(m.group(1)) if m else None


def arm_order(arms: Sequence[Arm], reps: int) -> list[tuple[int, Arm]]:
    """Repetition r runs the arms rotated left by r (ABCD, BCDA, CDAB, ...),
    so slow drift over the window (thermals, background jobs) is spread across
    arms instead of always landing on the last one."""
    n = len(arms)
    return [(r, arms[(r + i) % n]) for r in range(reps) for i in range(n)]


def flops_per_hour(n: int, seconds: float) -> Optional[float]:
    return n * 3600.0 / seconds if seconds and seconds > 0 else None


def gate(load1: float, power: str, threshold: float, allow_battery: bool = False) -> tuple[bool, str]:
    """Is the machine fit to time an arm? Returns (ok, reason-if-not)."""
    if power == "battery" and not allow_battery:
        return False, "on battery power (plug in; --allow-battery is for dry/smoke runs only)"
    if load1 >= threshold:
        return False, f"1-minute load average {load1:.2f} >= {threshold:.2f}"
    return True, ""


def median(xs: Sequence[float]) -> Optional[float]:
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


def mean_stdev(xs: Sequence[float]) -> tuple[Optional[float], Optional[float]]:
    xs = [x for x in xs if x is not None]
    if not xs:
        return None, None
    if len(xs) == 1:
        return xs[0], None
    return statistics.fmean(xs), statistics.stdev(xs)


@dataclass(frozen=True)
class Workload:
    name: str
    arms: tuple[Arm, ...]
    flops_file: Path
    flops: tuple[str, ...]
    subgame_file: Path
    solve_gb: Optional[float]  # None = the work command's default
    reps: int
    note: str


def _arms(cores: int, counts: Sequence[int]) -> tuple[Arm, ...]:
    return tuple(Arm(w, max(1, cores // w)) for w in counts)


def workload(name: str, cores: int) -> Workload:
    if name == "A":
        f = BENCHES / "fixtures" / "queue-bench-flops.txt"
        return Workload(
            name="A",
            arms=_arms(cores, [1, 2, 3, 4]),
            flops_file=f,
            flops=tuple(read_flops(f)),
            subgame_file=BENCHES / "fixtures" / "bench-3bp.json",
            solve_gb=1.0,
            reps=3,
            note="fixture bench-3bp x 8 flops; short (~15-25 min on the 12-core Mac)",
        )
    if name == "B":
        f = REPO / "solver" / "flops.txt"
        return Workload(
            name="B",
            arms=_arms(cores, [1, 2, 3]),
            flops_file=f,
            flops=tuple(read_flops(f)[:4]),
            subgame_file=REPO / "solver" / "subgames-m87f" / "l1-sb-bb-p50-s975.json",
            solve_gb=None,
            reps=1,
            note="production subgame x 4 flops at default sizes; long (~1-1.5 h)",
        )
    raise ValueError(f"no workload {name!r}")


@dataclass(frozen=True)
class Run:
    rep: int
    arm: Arm
    out: Path
    scratch: Path
    subgames: Path
    flops_file: Path
    schema: str


def plan_runs(w: Workload, work_root: Path, stamp: str, reps: Optional[int] = None) -> list[Run]:
    """One Run per (repetition, arm), each with its own out dir and schema."""
    stamp_id = re.sub(r"[^0-9a-zA-Z]", "", stamp).lower()
    runs = []
    for i, (rep, arm) in enumerate(arm_order(w.arms, reps or w.reps)):
        base = Path(work_root) / f"{w.name}-r{rep}-{arm.label}"
        runs.append(Run(
            rep=rep,
            arm=arm,
            out=base / "out",
            scratch=base / "scratch",
            subgames=base / "subgames",
            flops_file=base / "flops.txt",
            schema=f"bench_{stamp_id}_{w.name.lower()}_{i}_{arm.workers}x{arm.threads}",
        ))
    return runs


# --- machine probes (thin, best effort) ---------------------------------------------------


def _cmd(*argv: str) -> Optional[str]:
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=10, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None


def read_power() -> str:
    return parse_pmset(_cmd("pmset", "-g", "batt")) if platform.system() == "Darwin" else "unknown"


def read_swap_mib() -> Optional[float]:
    return parse_swapusage_mib(_cmd("sysctl", "vm.swapusage")) if platform.system() == "Darwin" else None


def read_swapouts() -> Optional[int]:
    return parse_vm_stat_swapouts(_cmd("vm_stat")) if platform.system() == "Darwin" else None


def load1() -> float:
    return os.getloadavg()[0]


def _repo_relative(p: Path) -> str:
    """Path relative to the repo when inside it, so committed results carry no home directory."""
    try:
        return str(Path(p).resolve().relative_to(REPO))
    except ValueError:
        return Path(p).name


def machine_info(binary: Path) -> dict:
    def sysctl(key):
        return _cmd("sysctl", "-n", key) if platform.system() == "Darwin" else None

    try:
        sv = solver_version(REPO)
    except (OSError, subprocess.SubprocessError):
        sv = None
    return {
        "hw.model": sysctl("hw.model"),
        "hw.memsize": sysctl("hw.memsize"),
        "hw.perflevel0.logicalcpu": sysctl("hw.perflevel0.logicalcpu"),
        "hw.perflevel1.logicalcpu": sysctl("hw.perflevel1.logicalcpu"),
        "platform": platform.platform(),
        "usable_cores": usable_cores(),
        "rustc": _cmd("rustc", "-V"),
        "git_sha": _cmd("git", "-C", str(REPO), "rev-parse", "HEAD"),
        "binary": _repo_relative(binary),
        "binary_sha256": file_sha256(binary),
        "solver_version": sv,
    }


class Sampler:
    """Samples load average and swap every ``interval`` seconds in a thread."""

    def __init__(self, interval: float) -> None:
        self.interval = interval
        self.samples: list[dict] = []
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._loop, daemon=True, name="bench-sampler")

    def _loop(self) -> None:
        while True:
            self.samples.append({"t": time.time(), "load1": load1(), "swap_used_mib": read_swap_mib()})
            if self._stop.wait(self.interval):
                return

    def __enter__(self) -> "Sampler":
        self._t.start()
        return self

    def __exit__(self, *exc) -> None:
        self._stop.set()
        self._t.join()

    def summary(self) -> dict:
        loads = [s["load1"] for s in self.samples]
        swaps = [s["swap_used_mib"] for s in self.samples if s["swap_used_mib"] is not None]
        return {
            "load1_min": min(loads) if loads else None,
            "load1_mean": statistics.fmean(loads) if loads else None,
            "load1_max": max(loads) if loads else None,
            "swap_used_mib_max": max(swaps) if swaps else None,
            "samples": len(self.samples),
        }


# --- running --------------------------------------------------------------------------


def _cli(args: list[str], env: dict, log_path: Optional[Path] = None) -> subprocess.CompletedProcess:
    cmd = [sys.executable, "-m", "infra.jobqueue", *args]
    if log_path is None:
        return subprocess.run(cmd, cwd=REPO, env=env, capture_output=True, text=True)
    with open(log_path, "w") as f:
        return subprocess.run(cmd, cwd=REPO, env=env, stdout=f, stderr=subprocess.STDOUT, text=True)


def _drop_schema(dsn: str, schema: str) -> None:
    try:
        import psycopg

        with psycopg.connect(dsn, autocommit=True) as conn:
            conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
    except Exception as exc:  # best effort; a leftover schema only costs disk
        print(f"warning: could not drop schema {schema}: {exc}", file=sys.stderr)


def wait_for_quiet(threshold: float, max_wait_s: float, poll_s: float = 15.0) -> tuple[bool, float]:
    deadline = time.monotonic() + max_wait_s
    while True:
        l1 = load1()
        if l1 < threshold:
            return True, l1
        if time.monotonic() >= deadline:
            return False, l1
        print(f"  waiting for load {l1:.2f} < {threshold:.2f} ...", flush=True)
        time.sleep(min(poll_s, max(0.0, deadline - time.monotonic())) or poll_s)


def execute_run(run: Run, w: Workload, binary: Path, dsn: str, opts) -> dict:
    run.out.parent.mkdir(parents=True, exist_ok=True)
    run.subgames.mkdir(parents=True, exist_ok=True)
    shutil.copy(w.subgame_file, run.subgames / w.subgame_file.name)
    run.flops_file.write_text("\n".join(w.flops) + "\n")
    env = {**os.environ, "JOBQUEUE_DSN": dsn}

    contaminated, gate_reason, load_before = False, "", load1()
    if not opts.no_load_gate:
        quiet, load_before = wait_for_quiet(opts.load_threshold, opts.load_wait)
        if not quiet:
            contaminated = True
            gate_reason = f"load {load_before:.2f} never fell below {opts.load_threshold:.2f} in {opts.load_wait:.0f}s"
            print(f"  CONTAMINATED: {gate_reason}", flush=True)

    enq = _cli(["enqueue", "--schema", run.schema, "--subgames", str(run.subgames), "--flops", str(run.flops_file),
                "--solver-version", f"bench-{run.schema}"], env)
    if enq.returncode != 0:
        raise RuntimeError(f"enqueue failed: {enq.stderr.strip()}")

    work_args = ["work", "--schema", run.schema, "--workers", str(run.arm.workers),
                 "--threads-per-worker", str(run.arm.threads), "--until-drained", "--idle-sleep", "0.5",
                 "--out", str(run.out), "--scratch", str(run.scratch), "--binary", str(binary)]
    if w.solve_gb is not None:
        work_args += ["--solve-gb", str(w.solve_gb)]
    swapouts_before = read_swapouts()
    started = time.time()
    with Sampler(opts.sample_interval) as sampler:
        t0 = time.monotonic()
        proc = _cli(work_args, env, log_path=run.out.parent / "work.log")
        makespan = time.monotonic() - t0
    ended = time.time()
    swapouts_after = read_swapouts()
    _drop_schema(dsn, run.schema)

    per_flop = []
    for meta_path in sorted(run.out.glob("*/*.ev.meta.json")):
        meta = json.loads(meta_path.read_text())
        prov = meta.get("provenance", {})
        per_flop.append({
            "subgame": meta.get("subgame"),
            "flop": meta.get("flop"),
            "solve_seconds": prov.get("solve_seconds"),
            "peak_rss_bytes": prov.get("peak_rss_bytes"),
            "threads": prov.get("threads"),
        })
    n = len(per_flop)
    rss = [f["peak_rss_bytes"] for f in per_flop if f["peak_rss_bytes"]]
    return {
        "rep": run.rep,
        "arm": run.arm.label,
        "workers": run.arm.workers,
        "threads": run.arm.threads,
        "schema": run.schema,
        "start_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(started)),
        "end_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ended)),
        "exit_code": proc.returncode,
        "makespan_s": round(makespan, 3),
        "flops_planned": len(w.flops),
        "flops_solved": n,
        "flops_per_hour": flops_per_hour(n, makespan) if n == len(w.flops) else None,
        "per_flop": per_flop,
        "peak_rss_bytes_max": max(rss) if rss else None,
        "load_before": load_before,
        **sampler.summary(),
        "swapouts_delta": (swapouts_after - swapouts_before)
        if swapouts_before is not None and swapouts_after is not None else None,
        "contaminated": contaminated,
        "gate_reason": gate_reason,
    }


def summarize(arms: Sequence[Arm], runs: list[dict]) -> list[dict]:
    """Per arm: clean-only mean ± sd (the headline when the machine was quiet),
    plus the median over EVERY completed run, contaminated or not. The median
    is there so a run on a machine that never got quiet still says something;
    it shrugs off a single load spike that a mean would not."""
    out = []
    for arm in arms:
        mine = [r for r in runs if r["arm"] == arm.label]
        completed = [r for r in mine if r["exit_code"] == 0 and r["flops_per_hour"]]
        clean = [r for r in completed if not r["contaminated"]]
        fph = mean_stdev([r["flops_per_hour"] for r in clean])
        mk = mean_stdev([r["makespan_s"] for r in clean])
        rss = [r["peak_rss_bytes_max"] for r in mine if r["peak_rss_bytes_max"]]
        out.append({
            "arm": arm.label,
            "runs": len(mine),
            "completed_runs": len(completed),
            "clean_runs": len(clean),
            "contaminated_runs": sum(r["contaminated"] for r in mine),
            "flops_per_hour_mean": fph[0],
            "flops_per_hour_stdev": fph[1],
            "makespan_s_mean": mk[0],
            "makespan_s_stdev": mk[1],
            "flops_per_hour_median_all": median([r["flops_per_hour"] for r in completed]),
            "makespan_s_median_all": median([r["makespan_s"] for r in completed]),
            "peak_rss_bytes_max": max(rss) if rss else None,
            "swapouts_delta_max": max((r["swapouts_delta"] or 0 for r in mine), default=None),
        })
    return out


def _fmt(x, nd=1, suffix=""):
    return "-" if x is None else f"{x:.{nd}f}{suffix}"


def markdown_table(summary: list[dict]) -> str:
    lines = [
        "| arm | clean runs | flops/hour, clean (mean ± sd) | makespan s, clean (mean ± sd) "
        "| flops/hour, all runs (median) | makespan s, all runs (median) "
        "| peak RSS/solve | swapouts | contaminated |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for s in summary:
        rss = s["peak_rss_bytes_max"]
        lines.append(
            f"| {s['arm']} | {s['clean_runs']}/{s['runs']} "
            f"| {_fmt(s['flops_per_hour_mean'])} ± {_fmt(s['flops_per_hour_stdev'])} "
            f"| {_fmt(s['makespan_s_mean'])} ± {_fmt(s['makespan_s_stdev'])} "
            f"| {_fmt(s.get('flops_per_hour_median_all'))} ({s.get('completed_runs', '-')}) "
            f"| {_fmt(s.get('makespan_s_median_all'))} "
            f"| {_fmt(rss / 1024**3 if rss else None, 2, ' GiB')} "
            f"| {s['swapouts_delta_max'] if s['swapouts_delta_max'] is not None else '-'} "
            f"| {s['contaminated_runs']} |"
        )
    return "\n".join(lines)


# --- entry point ---------------------------------------------------------------------------


def _positive_float(text: str) -> float:
    try:
        v = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a number, got {text!r}") from None
    if not v > 0:
        raise argparse.ArgumentTypeError("must be greater than 0")
    return v


def summarize_file(path: Path) -> int:
    """Re-print the table for a committed results file. Arms come from the
    runs themselves, in workers order, so files from any core count work."""
    doc = json.loads(Path(path).read_text())
    runs = doc.get("runs", [])
    arms = sorted({Arm(r["workers"], r["threads"]) for r in runs}, key=lambda a: (a.workers, a.threads))
    print(f"{path}: workload {doc.get('workload', '?')}, {len(runs)} runs")
    print(markdown_table(summarize(arms, runs)))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m infra.jobqueue.benchmark",
                                description="Queue throughput benchmark (issue #4). Run in a quiet window only.")
    p.add_argument("--production", action="store_true", help="workload B (production subgame, ~1-1.5 h)")
    p.add_argument("--dry-run", action="store_true", help="print the plan and checks; solve nothing")
    p.add_argument("--allow-battery", action="store_true", help="skip the AC-power check (dry/smoke runs only)")
    p.add_argument("--no-load-gate", action="store_true", help="skip the load-average wait (smoke runs only)")
    p.add_argument("--binary", default=str(DEFAULT_BINARY), help="root-ev executable")
    p.add_argument("--dsn", help="queue Postgres (default $JOBQUEUE_DSN); a schema per run is made and dropped")
    p.add_argument("--reps", type=int, help="override the workload's repetition count")
    p.add_argument("--max-load", "--load-threshold", dest="load_threshold", type=_positive_float, default=2.0,
                   metavar="LOAD",
                   help="before each arm, wait for the 1-minute load average to fall below this (default 2.0). "
                        "Absolute, not relative to the load at start: a baseline taken at start would quietly "
                        "accept whatever was already running. Raise it on a machine that idles higher "
                        "(e.g. --max-load 6 on a Mac idling at 3-5 with Docker up), and record why.")
    p.add_argument("--load-wait", type=float, default=900.0, help="seconds to wait for it before each arm")
    p.add_argument("--sample-interval", type=float, default=10.0, help="load/swap sampling period, seconds")
    p.add_argument("--results-dir", default=str(DEFAULT_RESULTS))
    p.add_argument("--work-root", help="where per-run out/scratch dirs go (default: a new temp dir)")
    p.add_argument("--summarize", metavar="FILE",
                   help="print the summary table for an existing results JSON and exit (runs and writes nothing)")
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    if args.summarize:
        return summarize_file(Path(args.summarize))
    cores = usable_cores()
    w = workload("B" if args.production else "A", cores)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    work_root = Path(args.work_root) if args.work_root else Path(tempfile.mkdtemp(prefix="potluck-queue-bench-"))
    runs = plan_runs(w, work_root, stamp, args.reps)
    results_path = Path(args.results_dir) / f"queue-{stamp}{'-production' if args.production else ''}.json"
    binary = Path(args.binary)

    print(f"workload {w.name}: {w.note}")
    print(f"  subgame {w.subgame_file.relative_to(REPO) if w.subgame_file.is_relative_to(REPO) else w.subgame_file}"
          f" x {len(w.flops)} flops ({', '.join(w.flops)})")
    print(f"  arms (workers x threads, {cores} cores): {', '.join(a.label for a in w.arms)}; "
          f"{args.reps or w.reps} repetition(s), rotated order; "
          f"per-solve size {'default' if w.solve_gb is None else f'{w.solve_gb} GiB'}")
    print("  checks: AC power" + (" (SKIPPED: --allow-battery)" if args.allow_battery else "")
          + f"; caffeinate -i for the whole run; before each arm wait up to {args.load_wait:.0f}s for 1-minute "
          f"load < {args.load_threshold}" + (" (SKIPPED: --no-load-gate)" if args.no_load_gate else "")
          + ", else mark the arm CONTAMINATED; sample load and swap every "
          f"{args.sample_interval:g}s; vm_stat swapouts before/after each arm")
    print(f"  results -> {results_path}")
    print(f"  per-run dirs under {work_root}")

    if args.dry_run:
        print("DRY RUN: nothing will be solved. Run order:")
        for r in runs:
            print(f"  rep {r.rep}  {r.arm.label:<5}  schema {r.schema}  out {r.out}")
        if not args.work_root:
            shutil.rmtree(work_root, ignore_errors=True)
        return 0

    power = read_power()
    ok, why = gate(0.0, power, args.load_threshold, allow_battery=args.allow_battery)
    if not ok:
        print(f"error: refusing to benchmark: {why}", file=sys.stderr)
        return 2
    dsn = args.dsn or os.environ.get("JOBQUEUE_DSN")
    if not dsn:
        print("error: need a queue database: pass --dsn or set JOBQUEUE_DSN (a throwaway Postgres)", file=sys.stderr)
        return 2
    if not (binary.is_file() and os.access(binary, os.X_OK)):
        print(f"error: --binary {binary} is not executable (cd solver && cargo build --release --locked)",
              file=sys.stderr)
        return 2

    caffeinate = None
    if shutil.which("caffeinate"):
        caffeinate = subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
    results: list[dict] = []
    doc = {
        "issue": 4,
        "workload": w.name,
        "workload_note": w.note,
        "subgame_file": str(w.subgame_file.relative_to(REPO)) if w.subgame_file.is_relative_to(REPO) else str(w.subgame_file),
        "flops": list(w.flops),
        "solve_gb": w.solve_gb,
        "power": power,
        "gates": {"load_threshold": args.load_threshold, "load_wait_s": args.load_wait,
                  "load_gate": not args.no_load_gate, "allow_battery": args.allow_battery},
        "machine": machine_info(binary),
        "start_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    try:
        for i, r in enumerate(runs, 1):
            print(f"[{i}/{len(runs)}] rep {r.rep} arm {r.arm.label} ...", flush=True)
            res = execute_run(r, w, binary, dsn, args)
            results.append(res)
            print(f"  exit {res['exit_code']}  {res['flops_solved']}/{res['flops_planned']} flops  "
                  f"makespan {res['makespan_s']:.1f}s  {_fmt(res['flops_per_hour'])} flops/h"
                  f"{'  CONTAMINATED' if res['contaminated'] else ''}", flush=True)
    finally:
        if caffeinate is not None:
            caffeinate.terminate()
    doc["end_utc"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    doc["runs"] = results
    doc["summary"] = summarize(w.arms, results)
    results_path.parent.mkdir(parents=True, exist_ok=True)
    results_path.write_text(json.dumps(doc, indent=2) + "\n")
    print()
    print(markdown_table(doc["summary"]))
    print(f"\nwrote {results_path}")
    if not args.work_root:
        shutil.rmtree(work_root, ignore_errors=True)
    return 0 if all(r["exit_code"] == 0 for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
