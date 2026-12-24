"""Import planning (pure) and the no-DB dry runs, on synthetic data."""
from __future__ import annotations

import pathlib

import pytest

import import_poker_tracker as imp
import normalize_poker_tracker_export as norm

FIX = pathlib.Path(__file__).resolve().parent / "fixtures" / "poker_tracker"
OWNER = "00000000-0000-0000-0000-000000000000"


@pytest.fixture(autouse=True)
def no_database(monkeypatch):
    def refuse():
        raise AssertionError("this path must not connect to a database")

    monkeypatch.setattr(imp, "_connect", refuse)


def sessions(name: str):
    return imp.sessions_from_blocks(norm.load_blocks(FIX / name))


def test_fresh_plan_creates_everything():
    plan = imp.plan_import(sessions("old.csv"), None)
    assert plan.ok
    assert [d for d, _ in plan.create] == ["2026-01-02", "2026-01-09", "2026-01-16", "2026-01-23"]
    assert plan.new_players == {"ALICE": "Alice", "BOB": "Bob", "CAROL": "Carol"}
    assert plan.reuse_players == {}


def test_incremental_plan_excludes_already_imported_sessions():
    old = sessions("old.csv")
    new = dict(old)
    new["2026-02-06"] = {"ALICE": (1000, 500), "DAVE": (1000, 1500)}
    plan = imp.plan_import(new, imp.existing_from_sessions(old))
    assert plan.ok
    assert [d for d, _ in plan.create] == ["2026-02-06"]
    assert plan.unchanged == sorted(old)
    # only the roster row a written session needs is created
    assert plan.new_players == {"DAVE": "Dave"}
    assert plan.reuse_players["ALICE"] == "baseline:ALICE"


def test_changed_imported_session_is_refused_not_overwritten():
    plan = imp.plan_import(sessions("new.csv"), imp.existing_from_sessions(sessions("old.csv")))
    assert not plan.ok
    assert [c.date for c in plan.conflicts] == ["2026-01-09", "2026-01-23"]
    text = imp.render_plan(plan, {})
    assert "REFUSED" in text and "group has" in text


def test_dates_missing_from_the_sheet_are_left_alone():
    # 2026-01-16 is in the group but not in this export: not deleted, not a conflict
    old = sessions("old.csv")
    trimmed = {d: s for d, s in old.items() if d != "2026-01-16"}
    plan = imp.plan_import(trimmed, imp.existing_from_sessions(old))
    assert plan.ok and plan.create == []


def test_players_match_by_exact_name_only():
    existing = imp.Existing(
        players=[imp.ExistingPlayer("p1", "Jon")],
        sessions={},
    )
    plan = imp.plan_import({"2026-03-01": {"JOHN": (100, 50), "JON": (100, 150)}}, existing)
    assert plan.reuse_players == {"JON": "p1"}
    assert plan.new_players == {"JOHN": "John"}


def test_archived_match_is_refused():
    existing = imp.Existing(players=[imp.ExistingPlayer("p1", "Alice", archived=True)])
    plan = imp.plan_import({"2026-03-01": {"ALICE": (100, 100)}}, existing)
    assert not plan.ok and "ARCHIVED" in plan.refusals[0]


def test_existing_session_compared_by_totals_not_entry_shape():
    # a night recorded live in the app with rebuys still matches the sheet's lump
    existing = imp.Existing(
        players=[imp.ExistingPlayer("p1", "Alice"), imp.ExistingPlayer("p2", "Bob")],
        sessions={"2026-03-01": {"alice": (300, 100), "bob": (100, 300)}},
    )
    plan = imp.plan_import({"2026-03-01": {"ALICE": (300, 100), "BOB": (100, 300)}}, existing)
    assert plan.ok and plan.unchanged == ["2026-03-01"] and plan.create == []


def test_fresh_dry_run_needs_no_database(capsys):
    rc = imp.main(["--owner-user-id", OWNER, "--dry-run",
                   "--input", str(FIX / "old.csv")])
    assert rc == 0
    out = capsys.readouterr().out
    assert "4 sessions, 3 players, 9 appearances, $460.00 through the books" in out
    assert "  roster: Alice" in out
    assert "dry run — nothing written" in out


def test_fresh_import_refuses_an_unbalanced_export(capsys):
    with pytest.raises(SystemExit):
        imp.main(["--owner-user-id", OWNER, "--dry-run",
                  "--input", str(FIX / "raw_mixed.csv")])
    assert "REFUSED" in capsys.readouterr().err


def test_incremental_dry_run_with_baseline_shows_only_new_sessions(tmp_path, capsys):
    newer = tmp_path / "newer.csv"
    newer.write_text(
        (FIX / "old.csv").read_text() + "2026-02-06,ALICE,1000,500\n2026-02-06,DAVE,1000,1500\n"
    )
    rc = imp.main(["--incremental", "--owner-user-id", OWNER, "--dry-run",
                   "--input", str(newer), "--baseline", str(FIX / "old.csv")])
    assert rc == 0
    out = capsys.readouterr().out
    assert "+ session 2026-02-06" in out
    assert "+ session 2026-01-02" not in out
    assert "+ roster: Dave" in out
    assert "no database contacted" in out


def test_incremental_dry_run_with_baseline_refuses_a_changed_session(capsys):
    rc = imp.main(["--incremental", "--owner-user-id", OWNER, "--dry-run",
                   "--input", str(FIX / "new.csv"), "--baseline", str(FIX / "old.csv")])
    assert rc == 1
    out = capsys.readouterr().out
    assert "! session 2026-01-09" in out and "REFUSED" in out


def test_report_needs_no_owner_and_import_does(capsys):
    with pytest.raises(SystemExit):
        imp.main(["--dry-run", "--input", str(FIX / "old.csv")])
    with pytest.raises(SystemExit):
        imp.main(["--owner-user-id", OWNER, "--baseline", str(FIX / "old.csv")])


class FakeCursor:
    """Records SQL so apply_plan's writes can be checked without a DB."""

    def __init__(self):
        self.calls: list[tuple[str, tuple]] = []
        self._n = 0

    def execute(self, sql, params=()):
        self.calls.append((" ".join(sql.split()), params))

    def fetchone(self):
        self._n += 1
        return (f"id{self._n}",)


def test_apply_plan_writes_imported_lumps_and_nothing_else():
    old = sessions("old.csv")
    new = dict(old)
    new["2026-02-06"] = {"ALICE": (1000, 0), "DAVE": (0, 1000)}
    plan = imp.plan_import(new, imp.existing_from_sessions(old))
    cur = FakeCursor()
    imp.apply_plan(cur, plan, "g1", OWNER)
    tables = [sql.split()[2] for sql, _ in cur.calls]
    assert set(tables) == {"group_players", "game_sessions", "session_players", "session_entries"}
    assert tables.count("game_sessions") == 1
    entries = [(sql, p) for sql, p in cur.calls if "session_entries" in sql]
    # zero sides are no entry; every entry is imported=true
    assert len(entries) == 2
    assert all("true" in sql for sql, _ in entries)
    assert sorted((p[2], p[4]) for _, p in entries) == [("in", 1000), ("out", 1000)]


def test_apply_plan_refuses_a_refused_plan():
    plan = imp.plan_import(sessions("new.csv"), imp.existing_from_sessions(sessions("old.csv")))
    with pytest.raises(AssertionError):
        imp.apply_plan(FakeCursor(), plan, "g1", OWNER)
