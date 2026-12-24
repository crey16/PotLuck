"""Behaviour beyond the scaffold's contract suite: input validation, the
store's edge cases, heartbeats and lease loss inside a worker, and real
concurrency against the in-memory backend."""

from __future__ import annotations

import json
import threading
import time
from collections import deque
from dataclasses import replace
from pathlib import Path

import pytest

from infra.jobqueue.plan import plan_jobs
from infra.jobqueue.queue import InMemoryQueue, JobState, LeaseLost, RetryPolicy
from infra.jobqueue.results import FilesystemResultStore, InvalidOutput, ResultRecord
from infra.jobqueue.solver import SolverRun
from infra.jobqueue.spec import JobSpec, idempotency_key
from infra.jobqueue.tests.conftest import RETRY, VISIBILITY_S
from infra.jobqueue.tests.fakes import FakeSolver, make_spec, root_ev_bytes, subgame_config
from infra.jobqueue.worker import Worker

# --- spec ---------------------------------------------------------------------


@pytest.mark.parametrize("flop", ["", "AcQc", "AcQcTdX", "acqctd", "1cQcTd", "AcAcTd", "../etc"])
def test_spec_rejects_malformed_flops(flop):
    with pytest.raises(ValueError):
        make_spec(flop=flop)


@pytest.mark.parametrize("spot", ["", "../escape", "a/b", ".hidden", "x..y"])
def test_spec_rejects_subgame_names_that_are_not_safe_directories(spot):
    with pytest.raises(ValueError):
        JobSpec(spot, subgame_config(), "AcQcTd", "v")


def test_spec_requires_a_solver_version():
    with pytest.raises(ValueError):
        make_spec(solver_version="")


def test_spec_round_trips_through_json():
    spec = make_spec()
    assert JobSpec.from_json(json.loads(json.dumps(spec.to_json()))) == spec


def test_key_cannot_collide_by_moving_characters_between_fields():
    # Naive concatenation would hash "Ac9c8d" + "1x" and "Ac9c8d1" + "x" alike.
    a = make_spec(solver_version="1x")
    b = replace(make_spec(), solver_version="x", config=dict(make_spec().config, spot="l1-sb-bb-p50-s9751"))
    assert idempotency_key(a) != idempotency_key(b)


# --- plan ---------------------------------------------------------------------


def _write(d: Path, cfg: dict, name: str | None = None) -> None:
    d.mkdir(exist_ok=True)
    (d / f"{name or cfg['spot']}.json").write_text(json.dumps(cfg))


def test_plan_refuses_two_different_configs_with_the_same_spot(tmp_path):
    _write(tmp_path / "a", subgame_config("l1-sb-bb-p50-s975", 50, 975))
    _write(tmp_path / "b", subgame_config("l1-sb-bb-p50-s975", 55, 975))
    (tmp_path / "f.txt").write_text("AcQcTd\n")
    with pytest.raises(ValueError, match="different config"):
        plan_jobs([tmp_path / "a", tmp_path / "b"], tmp_path / "f.txt", "v")


def test_plan_drops_duplicate_flops_so_completion_is_not_double_counted(tmp_path):
    _write(tmp_path / "a", subgame_config())
    (tmp_path / "f.txt").write_text("AcQcTd\nAcQd5h\nAcQcTd\n")
    assert [s.flop for s in plan_jobs([tmp_path / "a"], tmp_path / "f.txt", "v")] == ["AcQcTd", "AcQd5h"]


def test_plan_refuses_an_empty_subgame_dir(tmp_path):
    (tmp_path / "empty").mkdir()
    (tmp_path / "f.txt").write_text("AcQcTd\n")
    with pytest.raises(ValueError, match="no subgame configs"):
        plan_jobs([tmp_path / "empty"], tmp_path / "f.txt", "v")


# --- store --------------------------------------------------------------------


def test_output_without_its_meta_sidecar_does_not_count(store):
    # A crash between writing the output and writing the meta must read as
    # "not done" -- the safe direction.
    spec = make_spec()
    store.put(spec, root_ev_bytes(spec))
    store.meta_path_for(spec).unlink()
    assert store.get(spec) is None


def test_meta_naming_another_key_does_not_count(store):
    spec = make_spec()
    store.put(spec, root_ev_bytes(spec))
    meta = json.loads(store.meta_path_for(spec).read_text())
    meta["key"] = "0" * 64
    store.meta_path_for(spec).write_text(json.dumps(meta))
    assert store.get(spec) is None


def test_put_moves_aside_a_foreign_output_instead_of_deleting_it(store):
    old = make_spec(solver_version="solver@aaaa")
    new = make_spec(solver_version="solver@bbbb")
    store.put(old, root_ev_bytes(old))
    store.put(new, root_ev_bytes(new))

    assert store.has_valid(new) and not store.has_valid(old)
    d = store.root / new.subgame
    kept = [p.name for p in d.iterdir() if ".displaced-" in p.name]
    assert len(kept) == 2  # the old output and its meta, preserved
    assert sorted(p.name for p in d.glob("*.ev.json")) == ["AcQcTd.ev.json"]


def test_put_over_a_truncated_file_replaces_it(store):
    spec = make_spec()
    path = store.path_for(spec)
    path.parent.mkdir(parents=True)
    path.write_bytes(root_ev_bytes(spec)[:40])
    store.put(spec, root_ev_bytes(spec))
    assert store.has_valid(spec)


def test_first_valid_write_wins_when_outputs_differ(store):
    # Two holders of one job can both finish (a slow worker whose lease
    # expired, and the re-claimer); a nondeterministic solver can produce
    # different valid bytes. The store keeps the first and says so.
    spec = make_spec()
    first = store.put(spec, root_ev_bytes(spec, hands=3))
    second = store.put(spec, root_ev_bytes(spec, hands=2))
    assert second == first
    assert store.path_for(spec).read_bytes() == root_ev_bytes(spec, hands=3)


def test_concurrent_puts_leave_exactly_one_consistent_output(store):
    spec = make_spec()
    payloads = [root_ev_bytes(spec, hands=h) for h in (1, 2, 3, 4, 5)] * 4
    records: list[ResultRecord] = []
    mu = threading.Lock()

    def put(data):
        rec = store.put(spec, data)
        with mu:
            records.append(rec)

    threads = [threading.Thread(target=put, args=(p,)) for p in payloads]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len({r.sha256 for r in records}) == 1  # every caller saw the same winner
    assert store.get(spec) == records[0]
    assert not [p for p in (store.root / spec.subgame).iterdir() if ".tmp." in p.name]


def test_provenance_is_recorded_but_does_not_affect_validity(store):
    spec = make_spec()
    rec = store.put(spec, root_ev_bytes(spec), provenance={"binary_sha256": "ab" * 32})
    meta = json.loads(store.meta_path_for(spec).read_text())
    assert meta["provenance"] == {"binary_sha256": "ab" * 32}
    assert meta["solver_version"] == spec.solver_version
    assert store.get(spec) == rec


@pytest.mark.parametrize("bad", [b"[]", b'"x"', b"\xff\xfe", b"null"])
def test_validator_rejects_non_object_documents(bad):
    with pytest.raises(InvalidOutput):
        from infra.jobqueue.results import validate_root_ev_output

        validate_root_ev_output(bad, make_spec())


def test_validator_rejects_boolean_pot():
    spec = make_spec()
    doc = json.loads(root_ev_bytes(spec))
    doc["pot"] = True
    from infra.jobqueue.results import validate_root_ev_output

    with pytest.raises(InvalidOutput):
        validate_root_ev_output(json.dumps(doc).encode(), spec)


# --- worker: heartbeats and lease loss ------------------------------------------


class SlowSolver:
    """Advances the fake clock in steps while sleeping a little real time, so
    the worker's real heartbeat thread gets to run between steps."""

    def __init__(self, clock, steps: int, step_s: float, real_sleep_s: float = 0.03) -> None:
        self.clock, self.steps, self.step_s, self.real_sleep_s = clock, steps, step_s, real_sleep_s
        self.calls = 0

    def run(self, spec, workdir, timeout_s=None) -> SolverRun:
        self.calls += 1
        for _ in range(self.steps):
            self.clock.advance(self.step_s)
            time.sleep(self.real_sleep_s)
        return SolverRun(exit_code=0, output=root_ev_bytes(spec), log="ok", seconds=self.steps * self.step_s)


def _worker(queue, store, clock, tmp_path, runner, heartbeat_s, wid="w1"):
    return Worker(wid, queue, runner, store, clock, tmp_path / "scratch" / wid, heartbeat_interval_s=heartbeat_s)


def test_heartbeats_keep_a_long_solve_leased(queue, store, clock, tmp_path):
    spec = make_spec()
    res = queue.enqueue(spec)
    # 20 x 30s = 600s of solve against a 120s visibility timeout.
    w = _worker(queue, store, clock, tmp_path, SlowSolver(clock, steps=20, step_s=30), heartbeat_s=0.005)
    assert w.run_once() is True
    job = queue.get(res.job_id)
    assert job.state is JobState.DONE
    assert job.attempts == 1


def test_lost_lease_does_not_ack_and_the_next_holder_fast_acks(queue, store, clock, tmp_path):
    spec = make_spec()
    res = queue.enqueue(spec)
    slow = SlowSolver(clock, steps=1, step_s=VISIBILITY_S + 5, real_sleep_s=0)
    w = _worker(queue, store, clock, tmp_path, slow, heartbeat_s=3600)  # never heartbeats in time

    assert w.run_once() is True
    job = queue.get(res.job_id)
    assert job.state is JobState.PENDING           # its ack was refused (strict policy)
    assert "lease expired" in job.last_error
    assert store.has_valid(spec)                   # ...but the output is durable

    assert w.run_once() is True
    assert slow.calls == 1                         # no second solve
    job = queue.get(res.job_id)
    assert job.state is JobState.DONE and job.attempts == 2


def test_heartbeat_thread_is_stopped_even_when_the_solver_crashes(queue, store, clock, tmp_path):
    from infra.jobqueue.tests.fakes import SimulatedCrash

    queue.enqueue(make_spec())
    before = {t.name for t in threading.enumerate()}
    w = _worker(queue, store, clock, tmp_path, FakeSolver(script=deque(["crash"])), heartbeat_s=0.001)
    with pytest.raises(SimulatedCrash):
        w.run_once()
    leftover = {t.name for t in threading.enumerate()} - before
    assert not [n for n in leftover if n.startswith("heartbeat-")]


def test_scratch_dir_is_removed_after_each_attempt(queue, store, clock, tmp_path):
    queue.enqueue(make_spec())
    w = _worker(queue, store, clock, tmp_path, FakeSolver(script=deque(["fail"])), heartbeat_s=30)
    w.run_once()
    assert not any((tmp_path / "scratch" / "w1").iterdir())


def test_solver_that_cannot_start_is_nacked_not_crashed(queue, store, clock, tmp_path):
    class Broken:
        def run(self, *a, **k):
            raise FileNotFoundError("root-ev")

    res = queue.enqueue(make_spec())
    _worker(queue, store, clock, tmp_path, Broken(), heartbeat_s=30).run_once()
    job = queue.get(res.job_id)
    assert job.state is JobState.PENDING
    assert "could not run" in job.last_error


def test_exit_zero_without_a_file_is_nacked(queue, store, clock, tmp_path):
    class NoFile:
        def run(self, spec, workdir, timeout_s=None):
            return SolverRun(exit_code=0, output=None, log="", seconds=1)

    res = queue.enqueue(make_spec())
    _worker(queue, store, clock, tmp_path, NoFile(), heartbeat_s=30).run_once()
    assert "wrote no output" in queue.get(res.job_id).last_error


def test_run_forever_until_drained_processes_everything_and_returns(queue, store, clock, tmp_path):
    specs = [make_spec(flop=f) for f in ["AcQcTd", "AcQd5h", "Ac9c8d"]]
    queue.enqueue_many(specs)
    w = _worker(queue, store, clock, tmp_path, FakeSolver(), heartbeat_s=30)
    w.run_forever(threading.Event(), idle_sleep_s=0.001, until_drained=True)
    assert store.count_valid(specs) == 3


def test_run_forever_stops_when_the_event_is_set(queue, store, clock, tmp_path):
    stop = threading.Event()
    w = _worker(queue, store, clock, tmp_path, FakeSolver(), heartbeat_s=30)
    t = threading.Thread(target=w.run_forever, args=(stop,), kwargs={"idle_sleep_s": 0.01})
    t.start()
    time.sleep(0.05)
    stop.set()
    t.join(timeout=2)
    assert not t.is_alive()


# --- queue details ------------------------------------------------------------


def test_ack_with_a_record_for_another_job_is_refused(queue):
    queue.enqueue(make_spec())
    lease = queue.claim("w")
    other = make_spec(flop="AcQd5h")
    with pytest.raises(ValueError):
        queue.ack(lease, ResultRecord(idempotency_key(other), "0" * 64, 1, "x"))


def test_redrive_refuses_a_job_that_is_not_dead(queue):
    res = queue.enqueue(make_spec())
    with pytest.raises(ValueError):
        queue.redrive(res.job_id)


def test_dead_letter_keeps_the_reason(queue, clock):
    res = queue.enqueue(make_spec())
    for _ in range(RETRY.max_attempts):
        queue.claim("w")
        clock.advance(VISIBILITY_S + 1)
    queue.claim("w")
    (dead,) = queue.dead_letters()
    assert dead.job_id == res.job_id
    assert "lease expired" in dead.last_error


def test_in_memory_queue_never_hands_one_job_to_two_threads():
    from infra.jobqueue.clock import SystemClock

    q = InMemoryQueue(SystemClock(), visibility_timeout_s=600, retry=RetryPolicy())
    specs = [make_spec(flop=f"{r}c{s}d2h") for r in "3456789TJQKA" for s in "3456789TJQKA" if r != s][:120]
    q.enqueue_many(specs)
    claimed: list[str] = []
    mu = threading.Lock()

    def drain(wid):
        while (lease := q.claim(wid)) is not None:
            with mu:
                claimed.append(lease.job.job_id)
            q.ack(lease, ResultRecord(lease.job.key, "0" * 64, 1, "x"))

    threads = [threading.Thread(target=drain, args=(f"w{i}",)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(claimed) == len(set(claimed)) == len(specs)
    assert q.stats().done == len(specs)
