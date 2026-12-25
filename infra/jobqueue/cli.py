"""Command line: enqueue a plan, run N workers, show status, redrive dead jobs.

    python -m infra.jobqueue enqueue --subgames solver/subgames-m87f-priority solver/subgames-m87f \\
                                     --flops solver/flops.txt
    python -m infra.jobqueue work    --binary solver/target/release/root-ev --out /path/to/ev-out
    python -m infra.jobqueue status  --subgames ... --flops solver/flops.txt --out /path/to/ev-out
    python -m infra.jobqueue redrive --all

The queue database comes from ``--dsn`` or ``JOBQUEUE_DSN``. It is a small
Postgres beside the workers -- never the app's production database. Hosts
that look like Supabase are refused outright. ``DATABASE_URL`` is never read.

``work`` starts ONE worker by default, and that solve gets every core
(``RAYON_NUM_THREADS = cores``). The 2026-12-25 measurement found that one
12-thread solve beats several smaller concurrent ones on the 12-core Mac
(solver/PROFILING.md §8). ``--workers auto`` runs the RAM-derived MAXIMUM
instead, each solve with ``cores / workers`` threads; it only pays off on a
workload whose single solve stops scaling across cores. ``work`` prints its
decision as one ``concurrency:`` line before starting. See PARALLELISM.md
(issue #4).

See EXPLAINER.md for what each command does and why.
"""

from __future__ import annotations

import argparse
import logging
import multiprocessing as mp
import os
import signal
import socket
import sys
import tempfile
import threading
from pathlib import Path
from typing import Optional, Sequence

from infra.jobqueue.queue import RetryPolicy
from infra.jobqueue.resources import (
    DEFAULT_RESERVE_BYTES,
    DEFAULT_SOLVE_BYTES,
    GIB,
    Concurrency,
    OverCap,
    plan_concurrency,
    total_memory_bytes,
    usable_cores,
)
from infra.jobqueue.results import FilesystemResultStore
from infra.jobqueue.plan import plan_jobs
from infra.jobqueue.version import file_sha256, solver_version

REPO = Path(__file__).resolve().parents[2]
log = logging.getLogger("jobqueue")


class CliError(Exception):
    pass


# --- shared ------------------------------------------------------------------


def _dsn(args) -> str:
    dsn = args.dsn or os.environ.get("JOBQUEUE_DSN")
    if not dsn:
        raise CliError("no queue database: pass --dsn or set JOBQUEUE_DSN (a local/throwaway Postgres)")
    if "supabase" in dsn.lower():
        raise CliError(
            "refusing a Supabase DSN: the solver queue runs on its own Postgres, never the app's database"
        )
    return dsn


def _queue(args, dsn: Optional[str] = None):
    from infra.jobqueue.postgres import PostgresQueue  # psycopg only needed for DB commands

    retry = RetryPolicy(max_attempts=args.max_attempts, jitter=0.2)
    return PostgresQueue(
        dsn or _dsn(args),
        schema=args.schema,
        visibility_timeout_s=getattr(args, "visibility", 120.0),
        retry=retry,
    )


def _version(args) -> str:
    if args.solver_version:
        return args.solver_version
    v = solver_version(Path(args.repo))
    if v.endswith("-dirty") and not args.allow_dirty:
        raise CliError(
            f"solver source has uncommitted changes ({v}); commit them, or pass --allow-dirty "
            "for a throwaway run (outputs will be tagged -dirty and never match a clean plan)"
        )
    return v


def _plan(args):
    if not args.subgames or not args.flops:
        raise CliError("need --subgames DIR [DIR ...] and --flops FILE to build the plan")
    return plan_jobs([Path(d) for d in args.subgames], Path(args.flops), _version(args))


def _workers_arg(text: str):
    """argparse type for --workers: "auto" or a whole number >= 1."""
    if text == "auto":
        return "auto"
    try:
        n = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected 'auto' or a whole number, got {text!r}") from None
    if n < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return n


def _pick(flag, env, name: str, parse, default):
    """CLI flag, then environment variable ``name``, then ``default``."""
    if flag is not None:
        return flag
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return parse(raw)
    except ValueError:
        raise CliError(f"{name}={raw!r} is not a valid value") from None


def plan_work_concurrency(args, env=os.environ) -> Concurrency:
    """workers x threads for ``work``: flags, then env, then detected values.

    Raises CliError (exit 2) on a bad value or when more workers are asked
    for than RAM allows. Touches no database.
    """
    solve_gb = _pick(args.solve_gb, env, "JOBQUEUE_SOLVE_GB", float, DEFAULT_SOLVE_BYTES / GIB)
    reserve_gb = _pick(args.reserve_gb, env, "JOBQUEUE_RESERVE_GB", float, DEFAULT_RESERVE_BYTES / GIB)
    threads = _pick(args.threads_per_worker, env, "JOBQUEUE_THREADS_PER_WORKER", int, None)
    if not solve_gb > 0:
        raise CliError(f"per-solve size must be positive (--solve-gb / JOBQUEUE_SOLVE_GB), got {solve_gb}")
    if not reserve_gb >= 0:
        raise CliError(f"reserve must be zero or more (--reserve-gb / JOBQUEUE_RESERVE_GB), got {reserve_gb}")
    if threads is not None and threads < 1:
        raise CliError(f"threads per worker must be at least 1 (--threads-per-worker / "
                       f"JOBQUEUE_THREADS_PER_WORKER), got {threads}")
    try:
        ram = total_memory_bytes(env)
        cores = usable_cores(env)
    except ValueError as exc:  # a malformed JOBQUEUE_RAM_BYTES / JOBQUEUE_CORES
        raise CliError(str(exc)) from None
    try:
        return plan_concurrency(
            ram,
            cores,
            solve_bytes=int(solve_gb * GIB),
            reserve_bytes=int(reserve_gb * GIB),
            workers=args.workers,
            threads=threads,
        )
    except (OverCap, ValueError) as exc:
        raise CliError(str(exc)) from None


# --- commands ----------------------------------------------------------------


def cmd_enqueue(args) -> int:
    specs = _plan(args)
    q = _queue(args)
    try:
        results = q.enqueue_many(specs)
    finally:
        q.close()
    created = sum(r.created for r in results)
    print(f"planned {len(specs)} jobs (solver {specs[0].solver_version if specs else '-'}): "
          f"{created} new, {len(specs) - created} already queued")
    return 0


def _worker_main(cfg: dict, index: int) -> None:
    """Entry point of ONE worker process. Builds its own connection."""
    from infra.jobqueue.clock import SystemClock
    from infra.jobqueue.postgres import PostgresQueue
    from infra.jobqueue.solver import RootEvSubprocessRunner
    from infra.jobqueue.worker import Worker

    logging.basicConfig(level=cfg["log_level"], format=f"%(asctime)s w{index} %(levelname)s %(message)s")
    stop = threading.Event()
    # SIGTERM (Kubernetes, or the parent forwarding Ctrl-C): stop between jobs.
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    worker_id = f"{socket.gethostname()}-{os.getpid()}-{index}"
    queue = PostgresQueue(
        cfg["dsn"],
        schema=cfg["schema"],
        visibility_timeout_s=cfg["visibility"],
        retry=RetryPolicy(max_attempts=cfg["max_attempts"], jitter=0.2),
    )
    worker = Worker(
        worker_id=worker_id,
        queue=queue,
        runner=RootEvSubprocessRunner(Path(cfg["binary"]), threads=cfg["threads"]),
        store=FilesystemResultStore(Path(cfg["out"])),
        clock=SystemClock(),
        scratch_root=Path(cfg["scratch"]) / worker_id,
        heartbeat_interval_s=cfg["heartbeat"],
        solve_timeout_s=cfg["solve_timeout"],
        provenance={"binary_sha256": cfg["binary_sha256"], "worker_id": worker_id},
    )
    try:
        worker.run_forever(stop, idle_sleep_s=cfg["idle_sleep"], until_drained=cfg["until_drained"])
    except KeyboardInterrupt:
        pass  # the lease (if any) expires and the job is retried
    finally:
        queue.close()


def cmd_work(args) -> int:
    binary = Path(args.binary)
    if not (binary.is_file() and os.access(binary, os.X_OK)):
        raise CliError(f"--binary {binary} is not an executable file (build it: cd solver && cargo build --release)")
    if args.heartbeat * 2 > args.visibility:
        raise CliError("--heartbeat must be well under --visibility (at most half)")
    # Decide workers x threads BEFORE touching the database, so an over-cap
    # request fails fast and starts nothing.
    conc = plan_work_concurrency(args)
    dsn = _dsn(args)
    _queue(args, dsn).close()  # fail fast on a bad DSN, and create the table once
    cfg = {
        "dsn": dsn,
        "schema": args.schema,
        "binary": str(binary.resolve()),
        "binary_sha256": file_sha256(binary),
        "out": str(Path(args.out).resolve()),
        "scratch": str(Path(args.scratch or Path(tempfile.gettempdir()) / "potluck-jobqueue-scratch").resolve()),
        "visibility": args.visibility,
        "heartbeat": args.heartbeat,
        "solve_timeout": args.solve_timeout or None,
        "max_attempts": args.max_attempts,
        "idle_sleep": args.idle_sleep,
        "until_drained": args.until_drained,
        "log_level": logging.getLevelName(log.getEffectiveLevel()),
        "threads": conc.threads,
    }
    print(conc.summary(), flush=True)
    for reason in conc.reasons:
        print(f"note: {reason}", file=sys.stderr)
    ctx = mp.get_context("spawn")
    procs = [ctx.Process(target=_worker_main, args=(cfg, i), name=f"jobqueue-worker-{i}") for i in range(conc.workers)]
    for p in procs:
        p.start()

    def forward(signum, _frame):
        for p in procs:
            if p.is_alive():
                os.kill(p.pid, signal.SIGTERM)

    signal.signal(signal.SIGTERM, forward)
    try:
        for p in procs:
            p.join()
    except KeyboardInterrupt:
        # Ctrl-C already reached every process in the foreground group,
        # root-ev included. In-flight jobs are abandoned; their leases expire.
        for p in procs:
            p.join()
    bad = [p.exitcode for p in procs if p.exitcode not in (0, None)]
    return 1 if bad else 0


def cmd_status(args) -> int:
    have_db = bool(args.dsn or os.environ.get("JOBQUEUE_DSN"))
    if have_db:
        q = _queue(args)
        try:
            s = q.stats()
            dead = q.dead_letters()
        finally:
            q.close()
        print(f"queue ({args.schema}): pending {s.pending} · scheduled {s.scheduled} · leased {s.leased} · "
              f"done {s.done} · dead {s.dead}  (total {s.total})")
        if dead:
            print("dead letters (fix the cause, then: redrive JOB_ID or redrive --all):")
            for j in dead:
                reason = (j.last_error or "").strip().splitlines()[0][:160] if j.last_error else "?"
                print(f"  {j.job_id}  {j.spec.subgame}/{j.spec.flop}  attempts {j.attempts}  {reason}")
    if args.subgames or args.flops or args.out:
        if not args.out:
            raise CliError("completion needs --out (the result store) as well as --subgames/--flops")
        specs = _plan(args)
        store = FilesystemResultStore(Path(args.out))
        print(f"completion = VALID outputs in {args.out} against the plan (solver {specs[0].solver_version}):")
        by: dict[str, list] = {}
        for sp in specs:
            by.setdefault(sp.subgame, []).append(sp)
        total_ok = 0
        for subgame, group in by.items():
            ok = store.count_valid(group)
            total_ok += ok
            mark = "COMPLETE" if ok == len(group) else "partial: do not read (docs/14 partial-batch rule)"
            print(f"  {subgame:<28} {ok:>4}/{len(group):<4} {mark}")
        print(f"  {'total':<28} {total_ok:>4}/{len(specs):<4}")
    elif not have_db:
        raise CliError("nothing to show: pass --dsn/JOBQUEUE_DSN for the queue, and/or --subgames/--flops/--out")
    return 0


def cmd_redrive(args) -> int:
    q = _queue(args)
    try:
        if not args.all and not args.job_ids:
            raise CliError("name JOB_IDs to redrive, or pass --all")
        ids = [j.job_id for j in q.dead_letters()] if args.all else args.job_ids
        if not ids:
            print("no dead jobs")
            return 0
        for job_id in ids:
            j = q.redrive(job_id)
            print(f"redriven {j.job_id} {j.spec.subgame}/{j.spec.flop} (last error kept: {(j.last_error or '')[:80]!r})")
    finally:
        q.close()
    return 0


# --- parser ------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m infra.jobqueue", description="Solver job queue (issue #3).")
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)

    def db(sp):
        sp.add_argument("--dsn", help="queue Postgres DSN (default: $JOBQUEUE_DSN)")
        sp.add_argument("--schema", default="jobqueue", help="Postgres schema holding the jobs table")
        sp.add_argument("--max-attempts", type=int, default=5, help="claims before a job is dead-lettered")

    def plan(sp, required: bool):
        sp.add_argument("--subgames", nargs="+", required=required, metavar="DIR",
                        help="subgame config dirs, PRIORITY ORDER (first dir is solved first)")
        sp.add_argument("--flops", required=required, metavar="FILE", help="flop list, one per line")
        sp.add_argument("--solver-version", help="override the version computed from git")
        sp.add_argument("--repo", default=str(REPO), help="repo whose solver/ source defines the version")
        sp.add_argument("--allow-dirty", action="store_true", help="accept uncommitted solver source")

    e = sub.add_parser("enqueue", help="plan (subgame x flop) jobs and add the missing ones")
    db(e)
    plan(e, required=True)
    e.set_defaults(func=cmd_enqueue)

    w = sub.add_parser(
        "work",
        help="run worker processes on this machine (default: 1 worker using every core)",
        description="Run worker processes. Sizes are in GiB (2^30 bytes). Each worker runs one solve at a "
                    "time with cores / workers threads via RAYON_NUM_THREADS. The default is 1 worker using "
                    "every core: measured faster than several concurrent solves on the 12-core Mac "
                    "(solver/PROFILING.md section 8). --workers auto runs the RAM-derived maximum, "
                    "max(1, floor((RAM - reserve) / per-solve size)). Precedence for every knob: flag, then "
                    "environment variable, then detected value. See PARALLELISM.md.",
    )
    db(w)
    w.add_argument("--workers", type=_workers_arg, default=1,
                   help="a number (default 1: one solve with every core, the measured fastest; "
                        "solver/PROFILING.md section 8) or 'auto' (the maximum RAM allows; only worth it "
                        "when one solve stops scaling across cores). More than RAM allows is an error")
    w.add_argument("--threads-per-worker", type=int, default=None, metavar="N",
                   help="solver threads per solve (RAYON_NUM_THREADS); default cores / workers "
                        "(env JOBQUEUE_THREADS_PER_WORKER)")
    w.add_argument("--solve-gb", type=float, default=None, metavar="GiB",
                   help=f"peak memory of one solve in GiB; default {DEFAULT_SOLVE_BYTES / GIB:.1f} "
                        "(a 100%%-range solve; env JOBQUEUE_SOLVE_GB)")
    w.add_argument("--reserve-gb", type=float, default=None, metavar="GiB",
                   help=f"GiB of RAM left for everything else; default {DEFAULT_RESERVE_BYTES / GIB:.0f} "
                        "(env JOBQUEUE_RESERVE_GB). Detected RAM can be overridden with JOBQUEUE_RAM_BYTES, "
                        "cores with JOBQUEUE_CORES")
    w.add_argument("--binary", required=True, help="root-ev executable")
    w.add_argument("--out", required=True, help="result store root: <out>/<subgame>/<flop>.ev.json")
    w.add_argument("--scratch", help="private per-attempt solver dirs (default: system temp dir)")
    w.add_argument("--visibility", type=float, default=120.0, help="lease length, seconds")
    w.add_argument("--heartbeat", type=float, default=30.0, help="lease renewal interval, seconds")
    w.add_argument("--solve-timeout", type=float, default=3600.0, help="kill a solve after this many seconds (0 = never)")
    w.add_argument("--idle-sleep", type=float, default=5.0, help="poll interval when the queue is empty")
    w.add_argument("--until-drained", action="store_true", help="exit when nothing is pending, scheduled or leased")
    w.set_defaults(func=cmd_work)

    s = sub.add_parser("status", help="queue counts, dead letters, and per-subgame completion")
    db(s)
    plan(s, required=False)
    s.add_argument("--out", help="result store root to count valid outputs in")
    s.set_defaults(func=cmd_status)

    r = sub.add_parser("redrive", help="return dead jobs to the queue with attempts reset")
    db(r)
    r.add_argument("job_ids", nargs="*")
    r.add_argument("--all", action="store_true")
    r.set_defaults(func=cmd_redrive)
    return p


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    try:
        return args.func(args)
    except CliError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
