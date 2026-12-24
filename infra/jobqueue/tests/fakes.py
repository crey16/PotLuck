"""Test doubles. These are test infrastructure, not queue logic."""

from __future__ import annotations

import json
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Deque, Optional

from infra.jobqueue.solver import SolverRun
from infra.jobqueue.spec import JobSpec

FULL_RANGE = "22+,A2+,K2+,Q2+,J2+,T2+,92+,82+,72+,62+,52+,42+,32+"


def subgame_config(spot: str = "l1-sb-bb-p50-s975", pot: int = 50, stack: int = 975) -> dict:
    """Same shape as solver/subgames-m87f/*.json."""
    return {
        "spot": spot,
        "level": 1,
        "oopPos": "SB",
        "ipPos": "BB",
        "oop": FULL_RANGE,
        "ip": FULL_RANGE,
        "pot": pot,
        "stack": stack,
    }


def make_spec(
    flop: str = "AcQcTd",
    spot: str = "l1-sb-bb-p50-s975",
    pot: int = 50,
    stack: int = 975,
    solver_version: str = "solver@deadbeef",
) -> JobSpec:
    return JobSpec(
        subgame=spot,
        config=subgame_config(spot, pot, stack),
        flop=flop,
        solver_version=solver_version,
    )


def root_ev_bytes(spec: JobSpec, hands: int = 3) -> bytes:
    """A small but structurally valid root-ev output (real ones carry 1176 hands
    per player for 100% ranges, ~55 KB)."""
    names = ["AhKh", "AhKs", "2d2c", "7s6s", "QhJh"][:hands]
    player = {"hands": names, "ev": [12.5, -3.25, 0.0, 4.0, 1.5][:hands], "weight": [1.0 / hands] * hands}
    doc = {
        "flop": spec.flop,
        "pot": spec.config["pot"],
        "stack": spec.config["stack"],
        "exploitability": 0.137,
        "players": [player, dict(player)],
    }
    return json.dumps(doc, separators=(",", ":")).encode()


class FakeClock:
    def __init__(self, start: float = 1_000_000.0) -> None:
        self.t = start

    def now(self) -> float:
        return self.t

    def advance(self, seconds: float) -> None:
        self.t += seconds


class SimulatedCrash(BaseException):
    """Stands in for SIGKILL/OOM: escapes every ``except Exception``, so the
    worker gets no chance to ack or nack. BaseException on purpose."""


@dataclass
class FakeSolver:
    """In-memory stand-in for root-ev.

    ``script`` is consumed one entry per run; when empty, runs succeed.
    Entries: "ok", "fail" (exit 101, no file), "corrupt" (exit 0, truncated
    JSON -- the exit-status lie), "wrong_flop" (exit 0, valid JSON for another
    board), "crash" (raises SimulatedCrash mid-run).
    """

    script: Deque[str] = field(default_factory=deque)
    calls: list = field(default_factory=list)

    def run(self, spec: JobSpec, workdir: Path, timeout_s: Optional[float] = None) -> SolverRun:
        self.calls.append(spec)
        mode = self.script.popleft() if self.script else "ok"
        if mode == "ok":
            return SolverRun(exit_code=0, output=root_ev_bytes(spec), log="[x] solved", seconds=145.0)
        if mode == "fail":
            return SolverRun(exit_code=101, output=None, log="thread 'main' panicked", seconds=3.0)
        if mode == "corrupt":
            good = root_ev_bytes(spec)
            return SolverRun(exit_code=0, output=good[: len(good) // 2], log="[x] solved", seconds=145.0)
        if mode == "wrong_flop":
            other = JobSpec(spec.subgame, spec.config, "2c2d2h", spec.solver_version)
            return SolverRun(exit_code=0, output=root_ev_bytes(other), log="[x] solved", seconds=145.0)
        if mode == "crash":
            raise SimulatedCrash(f"killed while solving {spec.flop}")
        raise ValueError(f"unknown FakeSolver mode {mode!r}")


STUB_ROOT_EV = Path(__file__).with_name("stub_root_ev.py")


def write_stub_binary(dir: Path) -> Path:
    """An executable ``root-ev`` stand-in that runs stub_root_ev.py with this
    interpreter (the real binary takes minutes and ~11 GB)."""
    import os
    import sys

    dir.mkdir(parents=True, exist_ok=True)
    binary = dir / "root-ev"
    binary.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{STUB_ROOT_EV}" "$@"\n')
    binary.chmod(0o755)
    assert os.access(binary, os.X_OK)
    return binary
