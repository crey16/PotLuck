"""--report and the shared block checks, on synthetic fixtures only."""
from __future__ import annotations

import csv
import json
import pathlib

import pytest

import import_poker_tracker as imp
import normalize_poker_tracker_export as norm

FIX = pathlib.Path(__file__).resolve().parent / "fixtures" / "poker_tracker"


def report_for(name: str, roster: bool = False) -> dict:
    known = imp.load_known_players(FIX / "roster.txt" if roster else None, None)
    return imp.build_report(norm.load_blocks(FIX / name), known)


def codes(block: dict) -> set[str]:
    return {i["code"] for i in block["issues"]}


def by_label(report: dict) -> dict[str, dict]:
    return {b["label"]: b for b in report["blocks"] if b["label"] != "(blank)"}


def test_clean_block_has_no_issues():
    report = report_for("raw_mixed.csv", roster=True)
    assert codes(by_label(report)["2026-01-02"]) == set()


def test_blank_date_block_is_surfaced_not_dropped():
    report = report_for("raw_mixed.csv")
    blank = [b for b in report["blocks"] if b["label"] == "(blank)"]
    # the one with rows is an error; the trailing template is only info
    with_rows = [b for b in blank if b["players"]]
    assert len(with_rows) == 1
    assert "blank_date" in codes(with_rows[0])
    assert with_rows[0]["players"] == 2
    template = [b for b in blank if not b["players"]]
    assert [codes(b) for b in template] == [{"empty_template"}]


def test_unbalanced_block_reports_signed_difference():
    block = by_label(report_for("raw_mixed.csv"))["2026-01-09"]
    issue = next(i for i in block["issues"] if i["code"] == "unbalanced")
    # in minus out, the same sign as api.games.ledger_balance
    assert issue["cents"] == 2500
    assert block["balance_cents"] == 2500
    assert "+$25.00" in issue["message"]


def test_more_out_than_in_is_negative():
    blocks = norm.parse_normalized(
        [
            {"date": "2026-02-01", "player": "ALICE", "paid_in_cents": "100", "paid_out_cents": "300"},
            {"date": "2026-02-01", "player": "BOB", "paid_in_cents": "100", "paid_out_cents": "0"},
        ]
    )
    issue = next(i for i in norm.check_block(blocks[0]) if i.code == "unbalanced")
    assert issue.cents == -100
    assert "-$1.00" in issue.message


def test_duplicate_row():
    block = by_label(report_for("raw_mixed.csv"))["2026-01-16"]
    dup = [i for i in block["issues"] if i["code"] == "duplicate"]
    assert len(dup) == 1 and dup[0]["player"] == "BOB"
    assert dup[0]["severity"] == "error"


def test_new_player_against_roster_is_a_warning():
    report = report_for("raw_mixed.csv", roster=True)
    block = by_label(report)["2026-01-23"]
    unknown = [i for i in block["issues"] if i["code"] == "unknown_player"]
    assert [(i["player"], i["severity"]) for i in unknown] == [("ZED", "warning")]
    # without a roster nothing is "unknown"
    assert "unknown_player" not in codes(by_label(report_for("raw_mixed.csv"))["2026-01-23"])


def test_prior_export_counts_as_roster(tmp_path):
    known = imp.load_known_players(None, FIX / "old.csv")
    assert known == {"ALICE", "BOB", "CAROL"}


def test_negative_amount():
    block = by_label(report_for("raw_mixed.csv"))["2026-01-30"]
    neg = sorted(i["player"] for i in block["issues"] if i["code"] == "negative_amount")
    assert neg == ["ALICE", "BOB"]


def test_total_row_mismatch_and_missing_total():
    rows = [
        ["DATE", "3/1/26"], ["NAMES", "PAID (IN)", "PAID OUT"],
        ["ALICE", "$10.00", "$10.00"], ["TOTAL", "$20.00", "$10.00"],
        ["DATE", "3/2/26"], ["ALICE", "$5.00", "$5.00"],
    ]
    blocks = norm.parse_raw_export(rows)
    assert "total_mismatch" in {i.code for i in norm.check_block(blocks[0])}
    assert "missing_total" in {i.code for i in norm.check_block(blocks[1])}


def test_bad_and_unparseable_dates():
    blocks = norm.parse_raw_export(
        [["DATE", "2/30/26"], ["ALICE", "$1.00", "$1.00"], ["TOTAL", "$1.00", "$1.00"],
         ["DATE", "next friday"], ["BOB", "$1.00", "$1.00"], ["TOTAL", "$1.00", "$1.00"]]
    )
    assert [{i.code for i in norm.check_block(b)} for b in blocks] == [{"bad_date"}, {"bad_date"}]


def test_rows_after_total_without_date_row_are_surfaced():
    blocks = norm.parse_raw_export(
        [["DATE", "3/1/26"], ["ALICE", "$1.00", "$1.00"], ["TOTAL", "$1.00", "$1.00"],
         ["NAMES", "PAID (IN)", "PAID OUT"], ["BOB", "$2.00", "$2.00"], ["TOTAL", "$2.00", "$2.00"]]
    )
    assert len(blocks) == 2
    assert not blocks[1].has_date_row
    assert "blank_date" in {i.code for i in norm.check_block(blocks[1])}


def test_duplicate_date_across_blocks():
    blocks = norm.parse_raw_export(
        [["DATE", "3/1/26"], ["ALICE", "$1.00", "$1.00"], ["TOTAL", "$1.00", "$1.00"],
         ["DATE", "3/1/2026"], ["BOB", "$1.00", "$1.00"], ["TOTAL", "$1.00", "$1.00"]]
    )
    results = norm.check_blocks(blocks)
    assert [i.code for i in results[1][1]] == ["duplicate_date"]


def test_normalized_input_blank_date_is_its_own_block():
    blocks = norm.load_blocks(FIX / "old.csv")
    assert [b.date for b in blocks] == ["2026-01-02", "2026-01-09", "2026-01-16", "2026-01-23"]
    blocks = norm.parse_normalized(
        [{"date": "", "player": "ALICE", "paid_in_cents": "1", "paid_out_cents": "1"}]
    )
    assert "blank_date" in {i.code for i in norm.check_block(blocks[0])}


def test_cli_exit_codes_and_json(tmp_path, capsys):
    out = tmp_path / "r.json"
    rc = imp.main(["--report", "--input", str(FIX / "raw_mixed.csv"),
                   "--roster", str(FIX / "roster.txt"), "--json", str(out)])
    assert rc == 1
    text = capsys.readouterr().out
    assert "REFUSED" in text and "blank_date" in text
    data = json.loads(out.read_text())
    assert data["ok"] is False
    assert data["summary"]["issue_counts"]["unbalanced"] == 2

    assert imp.main(["--report", "--input", str(FIX / "raw_clean.csv")]) == 0
    assert "OK" in capsys.readouterr().out

    assert imp.main(["--report", "--input", str(FIX / "raw_clean.csv"), "--json", "-"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_normaliser_refuses_blank_date_block_instead_of_dropping_it(tmp_path):
    out = tmp_path / "log.csv"
    with pytest.raises(SystemExit) as exc:
        norm.main([str(FIX / "raw_mixed.csv"), "--out", str(out)])
    assert exc.value.code != 0
    assert not out.exists()


def test_normaliser_output_on_clean_export(tmp_path):
    out = tmp_path / "log.csv"
    norm.main([str(FIX / "raw_clean.csv"), "--out", str(out)])
    with out.open(newline="") as f:
        rows = list(csv.reader(f))
    assert rows == [
        ["date", "player", "paid_in_cents", "paid_out_cents"],
        ["2026-01-02", "ALICE", "10000", "15000"],
        ["2026-01-02", "BOB", "10000", "5000"],
        ["2026-01-09", "ALICE", "100000", "90000"],
        ["2026-01-09", "CAROL", "5000", "15000"],
        ["2026-01-09", "DAVE", "0", "0"],
    ]
    # and the normalised file round-trips through the report clean
    assert imp.build_report(norm.load_blocks(out))["ok"] is True


def test_money_and_dates():
    assert norm.money_to_cents("$1,226.00") == 122600
    assert norm.money_to_cents("-$9.5") == -950
    assert norm.normalise_date("8/2/26") == "2026-08-02"
    assert norm.normalise_date("7/23/2026") == "2026-07-23"
    with pytest.raises(ValueError):
        norm.money_to_cents("$1.2.3")
