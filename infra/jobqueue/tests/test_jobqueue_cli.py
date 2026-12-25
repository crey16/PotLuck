"""The CLI end to end: real worker PROCESSES, a real Postgres, the stub
root-ev. Proves the issue's demo criteria at the process level: N workers
share one plan with no job solved twice, a failing job dead-letters and can
be redriven, and status reports completion from valid outputs per subgame.

The Postgres cases skip without JOBQUEUE_TEST_DSN."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from infra.jobqueue.cli import main
from infra.jobqueue.tests.conftest import PG_DSN
from infra.jobqueue.tests.fakes import subgame_config, write_stub_binary

REPO = Path(__file__).resolve().parents[3]
FLOPS = ["AcQcTd", "AcQd5h", "Ac9c8d", "Ac7d4h", "Ac4c2d"]
VERSION = "solver@test"


def cli(*args: str, env: dict | None = None, check: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run(
        [sys.executable, "-m", "infra.jobqueue", *args],
        cwd=REPO,
        env={**os.environ, **(env or {})},
        capture_output=True,
        text=True,
        timeout=120,
    )
    if check and proc.returncode != 0:
        raise AssertionError(f"exit {proc.returncode}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
    return proc


@pytest.fixture
def batch(tmp_path, pg_schemas):
    new_schema, _ = pg_schemas
    sg = tmp_path / "subgames"
    sg.mkdir()
    for spot, pot, stack in [("l1-sb-bb-p50-s975", 50, 975), ("l2-sb-bb-p150-s925", 150, 925)]:
        (sg / f"{spot}.json").write_text(json.dumps(subgame_config(spot, pot, stack)))
    flops = tmp_path / "flops.txt"
    flops.write_text("\n".join(FLOPS) + "\n")
    return {
        "schema": new_schema(),
        "plan": ["--subgames", str(sg), "--flops", str(flops), "--solver-version", VERSION],
        "binary": write_stub_binary(tmp_path / "bin"),
        "out": tmp_path / "ev-out",
        "log": tmp_path / "solves.log",
        "env": {"JOBQUEUE_DSN": PG_DSN},
    }


def work(b, *extra, env=None):
    return cli(
        "work", "--schema", b["schema"], "--binary", str(b["binary"]), "--out", str(b["out"]),
        "--scratch", str(b["out"].parent / "scratch"), "--idle-sleep", "0.1", "--until-drained", *extra,
        env={**b["env"], "STUB_ROOT_EV_LOG": str(b["log"]), **(env or {})},
    )


def test_three_workers_drain_the_plan_with_no_job_solved_twice(batch):
    b = batch
    out = cli("enqueue", "--schema", b["schema"], *b["plan"], env=b["env"]).stdout
    assert "10 new" in out
    again = cli("enqueue", "--schema", b["schema"], *b["plan"], env=b["env"]).stdout
    assert "0 new, 10 already queued" in again

    # --solve-gb 0.001: the stub uses a few MB, so the RAM cap must not clamp
    # this to 1 on a small CI runner.
    work(b, "--workers", "3", "--solve-gb", "0.001", env={"STUB_ROOT_EV_SLEEP": "0.2"})

    solves = b["log"].read_text().splitlines()
    assert len(solves) == len(set(solves)) == 10
    status = cli("status", "--schema", b["schema"], *b["plan"], "--out", str(b["out"]), env=b["env"]).stdout
    assert "done 10" in status
    assert status.count("COMPLETE") == 2
    assert "10/10" in status
    metas = list(b["out"].glob("*/*.ev.meta.json"))
    assert len(metas) == 10
    assert json.loads(metas[0].read_text())["provenance"]["binary_sha256"]


def test_failing_job_dead_letters_then_redrive_completes_the_plan(batch):
    b = batch
    cli("enqueue", "--schema", b["schema"], *b["plan"], env=b["env"])
    work(b, "--max-attempts", "1", env={"STUB_ROOT_EV_FAIL": "Ac9c8d"})

    status = cli("status", "--schema", b["schema"], *b["plan"], "--out", str(b["out"]), env=b["env"]).stdout
    assert "dead 2" in status
    assert "solver exit 101" in status
    assert status.count("do not read") == 2  # one bad flop leaves BOTH subgames unreadable
    assert "8/10" in status

    redriven = cli("redrive", "--schema", b["schema"], "--all", env=b["env"]).stdout
    assert redriven.count("redriven") == 2
    work(b)
    status = cli("status", "--schema", b["schema"], *b["plan"], "--out", str(b["out"]), env=b["env"]).stdout
    assert status.count("COMPLETE") == 2 and "dead 0" in status


def test_completion_ignores_the_queue_and_counts_files(batch):
    # Corrupt one output after the fact: the queue still says done 10, but
    # completion -- the number that matters -- drops to 9.
    b = batch
    cli("enqueue", "--schema", b["schema"], *b["plan"], env=b["env"])
    work(b)
    victim = b["out"] / "l1-sb-bb-p50-s975" / "AcQcTd.ev.json"
    victim.write_bytes(victim.read_bytes()[:-10])
    status = cli("status", "--schema", b["schema"], *b["plan"], "--out", str(b["out"]), env=b["env"]).stdout
    assert "done 10" in status
    assert "9/10" in status and "4/5" in status


# --- no database needed ---------------------------------------------------------


def test_supabase_dsns_are_refused(capsys, monkeypatch):
    monkeypatch.delenv("JOBQUEUE_DSN", raising=False)
    rc = main(["status", "--dsn", "postgresql://u:p@db.example.supabase.co:5432/postgres"])
    assert rc == 2
    assert "Supabase" in capsys.readouterr().err


def test_a_missing_dsn_is_an_error_not_a_default(capsys, monkeypatch):
    monkeypatch.delenv("JOBQUEUE_DSN", raising=False)
    monkeypatch.setenv("DATABASE_URL", "postgresql://never-read")
    assert main(["redrive", "--all"]) == 2
    assert "JOBQUEUE_DSN" in capsys.readouterr().err


def test_dirty_solver_source_is_refused_without_allow_dirty(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("JOBQUEUE_DSN", raising=False)
    repo = tmp_path / "repo"
    (repo / "solver" / "src").mkdir(parents=True)
    (repo / "solver" / "src" / "lib.rs").write_text("fn a() {}\n")
    (repo / "solver" / "Cargo.toml").write_text("[package]\n")
    (repo / "solver" / "Cargo.lock").write_text("\n")
    git = ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run([*git, "init", "-q"], check=True)
    subprocess.run([*git, "add", "."], check=True)
    subprocess.run([*git, "commit", "-qm", "init"], check=True)

    from infra.jobqueue.version import solver_version

    clean = solver_version(repo)
    assert clean.startswith("solver@") and not clean.endswith("-dirty")
    (repo / "solver" / "src" / "lib.rs").write_text("fn b() {}\n")
    assert solver_version(repo) == clean + "-dirty"

    sg = tmp_path / "sg"
    sg.mkdir()
    (sg / "a.json").write_text(json.dumps(subgame_config()))
    (tmp_path / "f.txt").write_text("AcQcTd\n")
    rc = main(["status", "--subgames", str(sg), "--flops", str(tmp_path / "f.txt"),
               "--out", str(tmp_path / "out"), "--repo", str(repo)])
    assert rc == 2
    assert "uncommitted" in capsys.readouterr().err

    rc = main(["status", "--subgames", str(sg), "--flops", str(tmp_path / "f.txt"),
               "--out", str(tmp_path / "out"), "--repo", str(repo), "--allow-dirty"])
    assert rc == 0
    assert "0/1" in capsys.readouterr().out


def test_status_without_a_database_still_reports_completion(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("JOBQUEUE_DSN", raising=False)
    sg = tmp_path / "sg"
    sg.mkdir()
    (sg / "a.json").write_text(json.dumps(subgame_config()))
    (tmp_path / "f.txt").write_text("AcQcTd\nAcQd5h\n")
    rc = main(["status", "--subgames", str(sg), "--flops", str(tmp_path / "f.txt"),
               "--out", str(tmp_path / "out"), "--solver-version", VERSION])
    assert rc == 0
    out = capsys.readouterr().out
    assert "0/2" in out and "partial" in out


def test_work_refuses_a_heartbeat_that_is_not_well_under_the_lease(tmp_path, capsys):
    binary = write_stub_binary(tmp_path / "bin")
    rc = main(["work", "--dsn", "postgresql://unused", "--binary", str(binary), "--out", str(tmp_path),
               "--visibility", "60", "--heartbeat", "40"])
    assert rc == 2
    assert "heartbeat" in capsys.readouterr().err


def test_real_solver_version_is_computed_from_this_repo():
    from infra.jobqueue.version import solver_version

    v = solver_version(REPO)
    assert v.startswith("solver@")
    assert len(v.split("@")[1].removesuffix("-dirty")) == 16




# --- issue #4: workers x threads from RAM and cores ---------------------------------

GIB = 1024**3
MAC = {"JOBQUEUE_RAM_BYTES": str(48 * GIB), "JOBQUEUE_CORES": "12"}
MAC_LINE = "concurrency: 3 workers x 4 threads (RAM 48.0 GiB - reserve 8.0 GiB) / 11.2 GiB per solve; 12 cores"
# The default since the 2026-12-25 measurement (PROFILING.md §8): one solve with every core.
MAC_DEFAULT_LINE = ("concurrency: 1 workers x 12 threads; RAM would allow up to 3 "
                    "((RAM 48.0 GiB - reserve 8.0 GiB) / 11.2 GiB per solve, --workers auto); 12 cores")


def _env_threads(path: Path) -> list[str]:
    return [line.split()[1] for line in path.read_text().splitlines()]


def test_work_default_is_one_worker_with_every_core(batch, tmp_path):
    b = batch
    cli("enqueue", "--schema", b["schema"], *b["plan"], env=b["env"])
    env_log = tmp_path / "env.log"
    proc = work(b, env={**MAC, "STUB_ROOT_EV_ENV_LOG": str(env_log), "RAYON_NUM_THREADS": "3"})
    assert MAC_DEFAULT_LINE in proc.stdout
    threads = _env_threads(env_log)
    assert len(threads) == 10 and set(threads) == {"12"}


def test_work_auto_runs_as_many_workers_as_ram_allows_with_threads_split(batch, tmp_path):
    b = batch
    cli("enqueue", "--schema", b["schema"], *b["plan"], env=b["env"])
    env_log = tmp_path / "env.log"
    proc = work(b, "--workers", "auto", env={**MAC, "STUB_ROOT_EV_ENV_LOG": str(env_log), "RAYON_NUM_THREADS": "12"})
    assert MAC_LINE in proc.stdout
    threads = _env_threads(env_log)
    assert len(threads) == 10 and set(threads) == {"4"}
    metas = list(b["out"].glob("*/*.ev.meta.json"))
    prov = json.loads(metas[0].read_text())["provenance"]
    assert prov["threads"] == 4 and prov["peak_rss_bytes"] > 0


def test_work_explicit_workers_and_threads_reach_every_solve(batch, tmp_path):
    b = batch
    cli("enqueue", "--schema", b["schema"], *b["plan"], env=b["env"])
    env_log = tmp_path / "env.log"
    proc = work(b, "--workers", "2", "--threads-per-worker", "6",
                env={**MAC, "STUB_ROOT_EV_ENV_LOG": str(env_log)})
    assert "concurrency: 2 workers x 6 threads" in proc.stdout
    assert set(_env_threads(env_log)) == {"6"}


def test_work_refuses_more_workers_than_ram_allows_before_touching_the_database(tmp_path, capsys, monkeypatch):
    for k, v in MAC.items():
        monkeypatch.setenv(k, v)
    binary = write_stub_binary(tmp_path / "bin")
    # The DSN is unusable on purpose: reaching it would raise, not exit 2.
    rc = main(["work", "--dsn", "postgresql://nobody@127.0.0.1:1/none", "--binary", str(binary),
               "--out", str(tmp_path / "out"), "--workers", "5"])
    assert rc == 2
    err = capsys.readouterr().err
    assert "at most 3" in err and "--solve-gb" in err
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("bad", ["0", "-1", "many"])
def test_work_rejects_a_bad_workers_value(tmp_path, bad, capsys):
    with pytest.raises(SystemExit) as exc:
        main(["work", "--binary", "x", "--out", str(tmp_path), "--workers", bad])
    assert exc.value.code == 2


def _plan_for(argv: list[str], env: dict):
    from infra.jobqueue.cli import build_parser, plan_work_concurrency

    args = build_parser().parse_args(["work", "--binary", "x", "--out", "y", *argv])
    return plan_work_concurrency(args, env)


def test_concurrency_default_is_one_worker_with_every_core():
    c = _plan_for([], MAC)
    assert (c.workers, c.threads, c.cap) == (1, 12, 3)
    assert c.summary() == MAC_DEFAULT_LINE


def test_concurrency_auto_is_the_ram_derived_maximum():
    c = _plan_for(["--workers", "auto"], MAC)
    assert (c.workers, c.threads, c.cap) == (3, 4, 3)
    assert c.summary() == MAC_LINE


def test_concurrency_env_overrides_the_defaults():
    c = _plan_for(["--workers", "auto"], {**MAC, "JOBQUEUE_SOLVE_GB": "1", "JOBQUEUE_RESERVE_GB": "0",
                       "JOBQUEUE_THREADS_PER_WORKER": "2"})
    assert (c.workers, c.threads, c.cap) == (48, 2, 48)


def test_concurrency_flags_beat_env():
    env = {**MAC, "JOBQUEUE_SOLVE_GB": "1", "JOBQUEUE_RESERVE_GB": "0", "JOBQUEUE_THREADS_PER_WORKER": "2"}
    c = _plan_for(["--workers", "auto", "--solve-gb", "20", "--reserve-gb", "4", "--threads-per-worker", "5"], env)
    assert (c.workers, c.threads, c.cap) == (2, 5, 2)


def test_concurrency_rejects_bad_env_values():
    from infra.jobqueue.cli import CliError

    for k, v in [("JOBQUEUE_SOLVE_GB", "lots"), ("JOBQUEUE_SOLVE_GB", "0"), ("JOBQUEUE_RESERVE_GB", "-1"),
                 ("JOBQUEUE_THREADS_PER_WORKER", "0"), ("JOBQUEUE_RAM_BYTES", "48G")]:
        with pytest.raises(CliError, match=k):
            _plan_for([], {**MAC, k: v})


def test_work_help_says_gib():
    from infra.jobqueue.cli import build_parser

    sub = build_parser()._subparsers._group_actions[0].choices["work"]
    text = sub.format_help()
    assert "GiB" in text and "--threads-per-worker" in text and "auto" in text


def test_work_help_says_the_default_is_one_worker_and_auto_is_a_maximum():
    from infra.jobqueue.cli import build_parser

    sub = build_parser()._subparsers._group_actions[0].choices["work"]
    text = " ".join(sub.format_help().split())
    assert "default 1" in text and "maximum" in text and "PROFILING.md" in text
