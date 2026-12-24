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
