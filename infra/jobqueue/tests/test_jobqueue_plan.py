"""Shard plan: subgame configs x flop list, in priority order."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from infra.jobqueue.plan import plan_jobs
from infra.jobqueue.tests.fakes import subgame_config

REPO = Path(__file__).resolve().parents[3]


def write_dir(root: Path, name: str, spots: list[tuple[str, int, int]]) -> Path:
    d = root / name
    d.mkdir()
    for spot, pot, stack in spots:
        (d / f"{spot}.json").write_text(json.dumps(subgame_config(spot, pot, stack), indent=2))
    return d


def test_plan_is_subgames_times_flops(tmp_path):
    d = write_dir(tmp_path, "sg", [("l1-sb-bb-p50-s975", 50, 975), ("l2-sb-bb-p150-s925", 150, 925)])
    flops = tmp_path / "flops.txt"
    flops.write_text("AcQcTd\nAcQd5h\nAc9c8d\n")

    specs = plan_jobs([d], flops, "solver@deadbeef")

    assert [(s.subgame, s.flop) for s in specs] == [
        ("l1-sb-bb-p50-s975", "AcQcTd"),
        ("l1-sb-bb-p50-s975", "AcQd5h"),
        ("l1-sb-bb-p50-s975", "Ac9c8d"),
        ("l2-sb-bb-p150-s925", "AcQcTd"),
        ("l2-sb-bb-p150-s925", "AcQd5h"),
        ("l2-sb-bb-p150-s925", "Ac9c8d"),
    ]
    assert all(s.solver_version == "solver@deadbeef" for s in specs)
    assert specs[3].config["pot"] == 150


def test_priority_dir_first_and_duplicates_planned_once(tmp_path):
    # run-m87f.sh: subgames-m87f-priority (2 spots) then subgames-m87f (all 4).
    prio = write_dir(tmp_path, "prio", [("l1-sb-bb-p50-s975", 50, 975), ("l2-sb-bb-p150-s925", 150, 925)])
    full = write_dir(
        tmp_path,
        "full",
        [
            ("l1-hj-co-p65-s975", 65, 975),
            ("l1-sb-bb-p50-s975", 50, 975),
            ("l1-sb-btn-p60-s975", 60, 975),
            ("l2-sb-bb-p150-s925", 150, 925),
        ],
    )
    flops = tmp_path / "flops.txt"
    flops.write_text("AcQcTd\n")

    specs = plan_jobs([prio, full], flops, "v")
    assert [s.subgame for s in specs] == [
        "l1-sb-bb-p50-s975",
        "l2-sb-bb-p150-s925",
        "l1-hj-co-p65-s975",
        "l1-sb-btn-p60-s975",
    ]


def test_blank_lines_and_whitespace_in_flop_list_are_ignored(tmp_path):
    d = write_dir(tmp_path, "sg", [("l1-sb-bb-p50-s975", 50, 975)])
    flops = tmp_path / "flops.txt"
    flops.write_text("AcQcTd\r\n\n  AcQd5h \n\n")
    assert [s.flop for s in plan_jobs([d], flops, "v")] == ["AcQcTd", "AcQd5h"]


@pytest.mark.skipif(
    not (REPO / "solver" / "subgames-m87f").is_dir(),
    reason="needs the committed M8.7F subgame configs (solver/subgames-m87f*, commit dd284f6)",
)
def test_real_m87f_plan_is_100_jobs():
    specs = plan_jobs(
        [REPO / "solver" / "subgames-m87f-priority", REPO / "solver" / "subgames-m87f"],
        REPO / "solver" / "flops.txt",
        "v",
    )
    assert len(specs) == 4 * 25
    assert len({(s.subgame, s.flop) for s in specs}) == 100
