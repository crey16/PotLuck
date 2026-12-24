"""poker_tracker_diff.py on synthetic normalised logs."""
from __future__ import annotations

import json
import pathlib

import poker_tracker_diff as ptd

FIX = pathlib.Path(__file__).resolve().parent / "fixtures" / "poker_tracker"


def fixture_diff():
    return ptd.diff_sessions(
        ptd.load_sessions(FIX / "old.csv"), ptd.load_sessions(FIX / "new.csv")
    )


def test_new_removed_unchanged():
    d = fixture_diff()
    assert d.new == ["2026-01-30"]
    assert d.removed == ["2026-01-16"]
    assert d.unchanged == ["2026-01-02"]
    assert [c.date for c in d.changed] == ["2026-01-09", "2026-01-23"]


def test_changed_session_lists_per_player_changes():
    c = {c.date: c for c in fixture_diff().changed}["2026-01-23"]
    assert [(p.player, p.old, p.new) for p in c.players] == [
        ("CAROL", (4000, 7000), (6000, 9000))
    ]
    assert c.reattributed == []


def test_reattributed_row():
    c = {c.date: c for c in fixture_diff().changed}["2026-01-09"]
    assert [(p.player, p.old, p.new) for p in c.players] == [
        ("BOB", (5000, 8000), None),
        ("CAROL", (2000, 2000), (7000, 10000)),
    ]
    assert [(r.side, r.cents, r.from_player, r.to_player) for r in c.reattributed] == [
        ("in", 5000, "BOB", "CAROL"),
        ("out", 8000, "BOB", "CAROL"),
    ]


def test_partial_move_is_reattributed_but_unequal_amounts_are_not():
    old = {"d": {"A": (200, 0), "B": (50, 250)}}
    moved = {"d": {"A": (100, 0), "B": (150, 250)}}
    r = ptd.diff_sessions(old, moved).changed[0].reattributed
    assert [(x.side, x.cents, x.from_player, x.to_player) for x in r] == [("in", 100, "A", "B")]
    not_moved = {"d": {"A": (100, 0), "B": (120, 250)}}
    assert ptd.diff_sessions(old, not_moved).changed[0].reattributed == []


def test_identical_files_exit_zero(capsys):
    assert ptd.main([str(FIX / "old.csv"), str(FIX / "old.csv")]) == 0
    assert ptd.main([str(FIX / "old.csv"), str(FIX / "new.csv")]) == 1
    capsys.readouterr()
    assert ptd.main([str(FIX / "old.csv"), str(FIX / "new.csv"), "--json"]) == 1
    data = json.loads(capsys.readouterr().out)
    assert data["new"] == ["2026-01-30"]


def test_duplicate_player_is_trouble(tmp_path, capsys):
    bad = tmp_path / "bad.csv"
    bad.write_text(
        "date,player,paid_in_cents,paid_out_cents\n"
        "2026-01-02,ALICE,1,1\n2026-01-02,ALICE,1,1\n"
    )
    assert ptd.main([str(FIX / "old.csv"), str(bad)]) == 2
    assert "twice" in capsys.readouterr().err
