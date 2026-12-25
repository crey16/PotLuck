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
    build_parser,
    main,
    markdown_table,
    mean_stdev,
    median,
    parse_pmset,
    parse_swapusage_mib,
    parse_vm_stat_swapouts,
    plan_runs,
    summarize,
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


# --- --max-load and the all-runs median (2026-12-25 run: every arm contaminated) -----


def test_max_load_defaults_to_2_and_can_be_raised():
    assert build_parser().parse_args([]).load_threshold == 2.0
    assert build_parser().parse_args(["--max-load", "6"]).load_threshold == 6.0
    # the old spelling still works
    assert build_parser().parse_args(["--load-threshold", "3.5"]).load_threshold == 3.5


def test_max_load_must_be_positive():
    for bad in ["0", "-1", "lots"]:
        with pytest.raises(SystemExit):
            build_parser().parse_args(["--max-load", bad])


def test_dry_run_reports_the_max_load(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("JOBQUEUE_CORES", "12")
    rc = main(["--dry-run", "--allow-battery", "--max-load", "6", "--results-dir", str(tmp_path / "r"),
               "--work-root", str(tmp_path / "w")])
    assert rc == 0
    assert "load < 6" in capsys.readouterr().out


def test_median():
    assert median([]) is None
    assert median([3.0]) == 3.0
    assert median([96.5, 94.1, 264.5]) == 96.5
    assert median([1.0, 2.0, 3.0, 4.0]) == 2.5


def _run(arm, makespan, contaminated=True, exit_code=0, solved=8):
    w, t = (int(x) for x in arm.split("x"))
    return {"arm": arm, "workers": w, "threads": t, "makespan_s": makespan, "contaminated": contaminated,
            "exit_code": exit_code, "flops_solved": solved,
            "flops_per_hour": flops_per_hour(solved, makespan) if solved == 8 else None,
            "peak_rss_bytes_max": 680_000_000, "swapouts_delta": 0}


def test_summary_reports_an_all_runs_median_when_nothing_is_clean():
    runs = [_run("1x12", 96.5), _run("1x12", 94.1), _run("1x12", 264.5),
            _run("2x6", 101.3), _run("2x6", 102.3), _run("2x6", 204.9, exit_code=1)]
    s = {row["arm"]: row for row in summarize([Arm(1, 12), Arm(2, 6)], runs)}
    assert s["1x12"]["clean_runs"] == 0 and s["1x12"]["makespan_s_mean"] is None
    assert s["1x12"]["makespan_s_median_all"] == 96.5
    assert s["1x12"]["flops_per_hour_median_all"] == pytest.approx(8 * 3600 / 96.5)
    # a failed run is never averaged, contaminated or not
    assert s["2x6"]["completed_runs"] == 2
    assert s["2x6"]["makespan_s_median_all"] == pytest.approx(101.8)


def test_summary_keeps_clean_only_stats_beside_the_all_runs_median():
    runs = [_run("1x12", 90.0, contaminated=False), _run("1x12", 100.0, contaminated=False),
            _run("1x12", 300.0, contaminated=True)]
    (row,) = summarize([Arm(1, 12)], runs)
    assert row["clean_runs"] == 2 and row["makespan_s_mean"] == 95.0
    assert row["makespan_s_median_all"] == 100.0


def test_table_shows_the_all_runs_median_when_nothing_is_clean():
    runs = [_run("1x12", 96.5), _run("1x12", 94.1), _run("1x12", 264.5)]
    table = markdown_table(summarize([Arm(1, 12)], runs))
    assert "all runs" in table and "median" in table
    row = table.splitlines()[-1]
    assert "| 0/3 |" in row and "96.5" in row and "298.4" in row


def test_summarize_an_existing_results_file(tmp_path, capsys):
    doc = {"workload": "A", "runs": [_run("1x12", 96.5), _run("2x6", 101.3)]}
    path = tmp_path / "queue-x.json"
    path.write_text(json.dumps(doc))
    assert main(["--summarize", str(path)]) == 0
    out = capsys.readouterr().out
    assert "1x12" in out and "2x6" in out and "96.5" in out
    assert json.loads(path.read_text()) == doc  # the committed file is never rewritten


def test_machine_info_binary_path_has_no_home_directory(tmp_path):
    from infra.jobqueue import benchmark as b
    inside = b.REPO / "solver" / "target" / "release" / "root-ev"
    assert b._repo_relative(inside) == "solver/target/release/root-ev"
    outside = tmp_path / "bin" / "root-ev"
    assert b._repo_relative(outside) == "root-ev"
