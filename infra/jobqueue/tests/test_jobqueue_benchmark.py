"""benchmark.py: the queue throughput harness (issue #4).

The measurement itself runs in a scheduled quiet window, never in tests.
These cover the pure helpers, the dry run (which solves nothing), and one
end-to-end smoke run against the stub root-ev when a test Postgres exists."""

from __future__ import annotations

import json

import pytest

from infra.jobqueue.benchmark import (
    Arm,
    arm_order,
    flops_per_hour,
    gate,
    main,
    mean_stdev,
    parse_pmset,
    parse_swapusage_mib,
    parse_vm_stat_swapouts,
    plan_runs,
    workload,
)
from infra.jobqueue.tests.conftest import PG_DSN
from infra.jobqueue.tests.fakes import write_stub_binary

AC = "Now drawing from 'AC Power'\n -InternalBattery-0 (id=1)\t100%; charged; 0:00 remaining present: true\n"
BATT = "Now drawing from 'Battery Power'\n -InternalBattery-0 (id=1)\t88%; discharging; 7:14 remaining\n"


def test_parse_pmset():
    assert parse_pmset(BATT) == "battery"
    assert parse_pmset(AC) == "ac"
    assert parse_pmset("") == "unknown"
    assert parse_pmset(None) == "unknown"


def test_parse_swapusage_and_vm_stat():
    assert parse_swapusage_mib("vm.swapusage: total = 7168.00M  used = 5905.88M  free = 1262.12M  (encrypted)") == 5905.88
    assert parse_swapusage_mib("vm.swapusage: total = 0.00M  used = 0.00M  free = 0.00M") == 0.0
    assert parse_swapusage_mib("") is None
    assert parse_vm_stat_swapouts("Swapins:   3882918.\nSwapouts:   4959025.\n") == 4959025
    assert parse_vm_stat_swapouts("Pages free: 1.\n") is None


def test_arm_order_rotates_so_drift_is_spread_across_arms():
    a, b, c, d = (Arm(1, 12), Arm(2, 6), Arm(3, 4), Arm(4, 3))
    order = arm_order([a, b, c, d], 3)
    assert order == [
        (0, a), (0, b), (0, c), (0, d),
        (1, b), (1, c), (1, d), (1, a),
        (2, c), (2, d), (2, a), (2, b),
    ]
    # every arm appears once per repetition, and no arm is always first
    assert [arm for rep, arm in order if rep == 1] != [a, b, c, d]


def test_arm_label():
    assert Arm(3, 4).label == "3x4"


def test_flops_per_hour():
    assert flops_per_hour(8, 3600) == 8.0
    assert flops_per_hour(8, 1800) == 16.0
    assert flops_per_hour(8, 0) is None


def test_gate():
    ok, why = gate(load1=1.2, power="ac", threshold=2.0)
    assert ok and why == ""
    ok, why = gate(load1=3.5, power="ac", threshold=2.0)
    assert not ok and "load" in why
    ok, why = gate(load1=0.5, power="battery", threshold=2.0)
    assert not ok and "battery" in why
    ok, why = gate(load1=0.5, power="battery", threshold=2.0, allow_battery=True)
    assert ok
    ok, why = gate(load1=0.5, power="unknown", threshold=2.0)
    assert ok  # a desktop Linux box has no pmset; that is not a failure


def test_mean_stdev():
    assert mean_stdev([]) == (None, None)
    assert mean_stdev([4.0]) == (4.0, None)
    m, s = mean_stdev([2.0, 4.0, 6.0])
    assert m == 4.0 and abs(s - 2.0) < 1e-12


def test_every_run_gets_a_fresh_out_dir_and_schema(tmp_path):
    w = workload("A", cores=12)
    runs = plan_runs(w, tmp_path, stamp="20261225T000000Z", reps=3)
    assert len(runs) == 4 * 3
    outs = [r.out for r in runs]
    schemas = [r.schema for r in runs]
    assert len(set(outs)) == len(outs)
    assert len(set(schemas)) == len(schemas)
    # schema names must be valid unquoted Postgres identifiers
    assert all(s.replace("_", "").isalnum() and s[0].isalpha() and len(s) < 63 for s in schemas)


def test_workload_a_is_the_fixture_with_four_arms():
    w = workload("A", cores=12)
    assert [a.label for a in w.arms] == ["1x12", "2x6", "3x4", "4x3"]
    assert w.solve_gb == 1.0 and w.reps == 3
    assert w.flops_file.name == "queue-bench-flops.txt"
    assert len(w.flops) == 8


def test_workload_b_is_production_shape_at_default_sizes():
    w = workload("B", cores=12)
    assert [a.label for a in w.arms] == ["1x12", "2x6", "3x4"]
    assert w.solve_gb is None and w.reps == 1
    assert w.subgame_file.name == "l1-sb-bb-p50-s975.json"
    assert len(w.flops) == 4


def test_arms_follow_the_core_count():
    assert [a.label for a in workload("A", cores=8).arms] == ["1x8", "2x4", "3x2", "4x2"]


def test_dry_run_plans_and_solves_nothing(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("JOBQUEUE_CORES", "12")
    results = tmp_path / "results"
    rc = main(["--dry-run", "--allow-battery", "--results-dir", str(results), "--work-root", str(tmp_path / "w")])
    assert rc == 0
    out = capsys.readouterr().out
    assert "DRY RUN" in out
    for label in ["1x12", "2x6", "3x4", "4x3"]:
        assert label in out
    assert "load" in out and "AC power" in out
    assert not results.exists()


def test_a_real_run_refuses_battery_power(tmp_path, capsys, monkeypatch):
    import infra.jobqueue.benchmark as bm

    monkeypatch.setattr(bm, "read_power", lambda: "battery")
    monkeypatch.setenv("JOBQUEUE_DSN", "postgresql://unused")
    rc = main(["--results-dir", str(tmp_path / "r"), "--binary", str(write_stub_binary(tmp_path / "bin"))])
    assert rc == 2
    assert "battery" in capsys.readouterr().err


def test_a_real_run_needs_a_database(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("JOBQUEUE_DSN", raising=False)
    rc = main(["--allow-battery", "--results-dir", str(tmp_path / "r"),
               "--binary", str(write_stub_binary(tmp_path / "bin"))])
    assert rc == 2
    assert "JOBQUEUE_DSN" in capsys.readouterr().err


@pytest.mark.skipif(not PG_DSN, reason="JOBQUEUE_TEST_DSN not set")
def test_smoke_run_with_the_stub_writes_a_results_file(tmp_path, capsys, monkeypatch, pg_schemas):
    monkeypatch.setenv("JOBQUEUE_DSN", PG_DSN)
    monkeypatch.setenv("JOBQUEUE_CORES", "4")
    results = tmp_path / "results"
    rc = main([
        "--binary", str(write_stub_binary(tmp_path / "bin")), "--allow-battery", "--no-load-gate",
        "--reps", "1", "--results-dir", str(results), "--work-root", str(tmp_path / "w"),
        "--sample-interval", "0.2",
    ])
    assert rc == 0, capsys.readouterr().err
    files = list(results.glob("queue-*.json"))
    assert len(files) == 1
    doc = json.loads(files[0].read_text())
    assert doc["workload"] == "A"
    assert [a["arm"] for a in doc["summary"]] == ["1x4", "2x2", "3x1", "4x1"]
    for run in doc["runs"]:
        assert run["exit_code"] == 0
        assert run["flops_solved"] == 8
        assert run["flops_per_hour"] > 0
        assert len(run["per_flop"]) == 8
        assert all(f["threads"] == run["threads"] for f in run["per_flop"])
        assert run["contaminated"] is False
    assert "binary_sha256" in doc["machine"]
    table = capsys.readouterr().out
    assert "| arm |" in table and "flops/hour" in table
    # the harness drops every schema it made
    import psycopg

    with psycopg.connect(PG_DSN) as conn:
        names = [r["schema"] for r in doc["runs"]]
        left = conn.execute("SELECT nspname FROM pg_namespace WHERE nspname = ANY(%s)", (names,)).fetchall()
    assert left == []
