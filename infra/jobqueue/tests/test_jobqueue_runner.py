"""RootEvSubprocessRunner and the worker against a REAL subprocess (the stub
root-ev), so exit codes, missing files and timeouts are exercised for real."""

from __future__ import annotations

from collections import deque

import pytest

from infra.jobqueue.queue import JobState
from infra.jobqueue.solver import RootEvSubprocessRunner
from infra.jobqueue.tests.fakes import make_spec, write_stub_binary
from infra.jobqueue.worker import Worker


@pytest.fixture
def runner(tmp_path):
    return RootEvSubprocessRunner(write_stub_binary(tmp_path / "bin"))


def test_runner_returns_the_bytes_the_solver_wrote(runner, tmp_path):
    spec = make_spec()
    run = runner.run(spec, tmp_path / "work")
    assert run.exit_code == 0 and not run.timed_out
    assert run.output and b'"flop": "AcQcTd"' in run.output
    assert "solved" in run.log


def test_runner_reports_a_panic_with_no_output(runner, tmp_path, monkeypatch):
    monkeypatch.setenv("STUB_ROOT_EV_FAIL", "AcQcTd")
    run = runner.run(make_spec(), tmp_path / "work")
    assert run.exit_code == 101
    assert run.output is None
    assert "panicked" in run.log


def test_runner_times_out_a_hung_solve(runner, tmp_path, monkeypatch):
    monkeypatch.setenv("STUB_ROOT_EV_SLEEP", "30")
    run = runner.run(make_spec(), tmp_path / "work", timeout_s=0.5)
    assert run.timed_out
    assert run.output is None
    assert run.seconds < 10


def test_worker_nacks_a_timeout_and_stores_nothing(queue, store, clock, tmp_path, runner, monkeypatch):
    monkeypatch.setenv("STUB_ROOT_EV_SLEEP", "30")
    spec = make_spec()
    res = queue.enqueue(spec)
    Worker("w1", queue, runner, store, clock, tmp_path / "scratch", solve_timeout_s=0.5).run_once()
    job = queue.get(res.job_id)
    assert job.state is JobState.PENDING
    assert job.last_error.startswith("timed out")
    assert store.count_valid([spec]) == 0


def test_worker_nacks_exit_zero_with_truncated_output(queue, store, clock, tmp_path, runner, monkeypatch):
    monkeypatch.setenv("STUB_ROOT_EV_CORRUPT", "AcQcTd")
    spec = make_spec()
    res = queue.enqueue(spec)
    Worker("w1", queue, runner, store, clock, tmp_path / "scratch").run_once()
    job = queue.get(res.job_id)
    assert job.state is JobState.PENDING
    assert "invalid" in job.last_error
    assert not store.path_for(spec).exists()  # the solver never writes into the store


def test_worker_end_to_end_with_real_subprocess(queue, store, clock, tmp_path, runner):
    specs = [make_spec(flop=f) for f in ["AcQcTd", "AcQd5h"]]
    queue.enqueue_many(specs)
    w = Worker("w1", queue, runner, store, clock, tmp_path / "scratch", provenance={"binary_sha256": "x"})
    while w.run_once():
        pass
    assert store.count_valid(specs) == 2
    assert queue.stats().done == 2


# --- issue #4: thread count per solve, and peak memory per solve -------------------


def _env_log(tmp_path, monkeypatch):
    log = tmp_path / "env.log"
    monkeypatch.setenv("STUB_ROOT_EV_ENV_LOG", str(log))
    return log


def test_runner_sets_rayon_threads_for_the_child(tmp_path, monkeypatch):
    log = _env_log(tmp_path, monkeypatch)
    monkeypatch.delenv("RAYON_NUM_THREADS", raising=False)
    r = RootEvSubprocessRunner(write_stub_binary(tmp_path / "bin"), threads=4)
    run = r.run(make_spec(), tmp_path / "work")
    assert run.exit_code == 0
    assert log.read_text().split() == ["AcQcTd", "4"]
    assert run.threads == 4


def test_runner_without_threads_passes_the_parent_environment_through(tmp_path, monkeypatch):
    log = _env_log(tmp_path, monkeypatch)
    monkeypatch.setenv("RAYON_NUM_THREADS", "7")
    run = RootEvSubprocessRunner(write_stub_binary(tmp_path / "bin")).run(make_spec(), tmp_path / "work")
    assert log.read_text().split() == ["AcQcTd", "7"]
    assert run.threads is None


def test_runner_without_threads_and_no_parent_setting_leaves_it_unset(tmp_path, monkeypatch):
    log = _env_log(tmp_path, monkeypatch)
    monkeypatch.delenv("RAYON_NUM_THREADS", raising=False)
    RootEvSubprocessRunner(write_stub_binary(tmp_path / "bin")).run(make_spec(), tmp_path / "work")
    assert log.read_text().split() == ["AcQcTd", "-"]


def test_runner_threads_override_a_parent_setting(tmp_path, monkeypatch):
    log = _env_log(tmp_path, monkeypatch)
    monkeypatch.setenv("RAYON_NUM_THREADS", "12")
    RootEvSubprocessRunner(write_stub_binary(tmp_path / "bin"), threads=4).run(make_spec(), tmp_path / "work")
    assert log.read_text().split() == ["AcQcTd", "4"]
    import os

    assert os.environ["RAYON_NUM_THREADS"] == "12"  # the worker's own environment is untouched


def test_runner_rejects_a_nonsense_thread_count(tmp_path):
    with pytest.raises(ValueError):
        RootEvSubprocessRunner(write_stub_binary(tmp_path / "bin"), threads=0)


def test_runner_reports_peak_rss_of_the_child(runner, tmp_path):
    run = runner.run(make_spec(), tmp_path / "work")
    # A Python interpreter peaks at several MB; anything under 1 MB means the
    # KiB-vs-bytes normalisation is wrong.
    assert run.peak_rss_bytes is not None and run.peak_rss_bytes > 1024 * 1024
    assert run.peak_rss_bytes < 2 * 1024**3


def test_runner_timeout_still_kills_and_reaps(runner, tmp_path, monkeypatch):
    monkeypatch.setenv("STUB_ROOT_EV_SLEEP", "30")
    run = runner.run(make_spec(), tmp_path / "work", timeout_s=0.5)
    assert run.timed_out and run.exit_code == -1
    assert run.seconds < 10


def test_runner_keeps_only_the_log_tail(tmp_path, monkeypatch):
    # A chatty solver must neither deadlock on a full pipe nor flood last_error.
    script = tmp_path / "bin" / "root-ev"
    script.parent.mkdir(parents=True)
    script.write_text('#!/bin/sh\ni=0\nwhile [ $i -lt 20000 ]; do echo "iteration $i"; i=$((i+1)); done\nexit 3\n')
    script.chmod(0o755)
    run = RootEvSubprocessRunner(script).run(make_spec(), tmp_path / "work", timeout_s=30)
    assert run.exit_code == 3
    assert len(run.log) <= 4000
    assert "iteration 19999" in run.log


@pytest.mark.parametrize(
    "system, raw, expected",
    [("Darwin", 5_000_000, 5_000_000), ("Linux", 5_000, 5_000 * 1024), ("Linux", 0, None)],
)
def test_maxrss_is_normalised_to_bytes(system, raw, expected):
    from infra.jobqueue.solver import maxrss_bytes

    assert maxrss_bytes(raw, system) == expected


def test_worker_records_threads_peak_rss_and_solve_time_in_provenance(queue, store, clock, tmp_path):
    import json

    spec = make_spec()
    queue.enqueue(spec)
    runner = RootEvSubprocessRunner(write_stub_binary(tmp_path / "bin"), threads=4)
    Worker("w1", queue, runner, store, clock, tmp_path / "scratch", provenance={"binary_sha256": "x"}).run_once()
    meta = json.loads(next((tmp_path / "ev-out").glob("*/*.ev.meta.json")).read_text())
    prov = meta["provenance"]
    assert prov["binary_sha256"] == "x"
    assert prov["threads"] == 4
    assert prov["peak_rss_bytes"] > 1024 * 1024
    assert prov["solve_seconds"] >= 0
