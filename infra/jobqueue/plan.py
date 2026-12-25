"""Turn a subgame directory + flop list into job specs (the shard plan).

Mirrors what ``solver/run-m87f.sh`` iterates today: every ``<dir>/*.json``
subgame x every non-blank line of the flops file. Order is priority: the
caller passes the priority subgames first (as run-m87f.sh's two passes do),
and duplicates collapse here (and, again, via the idempotency key at enqueue
time).

The plan is also the DENOMINATOR of completion: ``status`` counts valid
outputs against the plan, never against whatever happens to be in the queue.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Sequence

from infra.jobqueue.spec import JobSpec


def read_flops(flops_file: Path) -> list[str]:
    """Non-blank, stripped lines, in file order, duplicates dropped."""
    seen: dict[str, None] = {}
    for line in Path(flops_file).read_text().splitlines():
        flop = line.strip()
        if flop:
            seen.setdefault(flop, None)
    return list(seen)


def plan_jobs(subgame_dirs: Sequence[Path], flops_file: Path, solver_version: str) -> list[JobSpec]:
    """One JobSpec per (subgame, flop), subgame dirs in the given order, files
    sorted by name within a dir, flops in file order. Blank lines and
    surrounding whitespace in the flops file are ignored. A subgame that
    appears in more than one dir is planned once (first occurrence wins) --
    but only if both copies are the same config; two different configs
    claiming the same ``spot`` name is an error, not a dedupe."""
    flops = read_flops(flops_file)
    configs: dict[str, dict] = {}
    for d in subgame_dirs:
        files = sorted(Path(d).glob("*.json"))
        if not files:
            raise ValueError(f"no subgame configs (*.json) in {d}")
        for f in files:
            cfg = json.loads(f.read_text())
            spot = cfg.get("spot")
            if not isinstance(spot, str) or not spot:
                raise ValueError(f"{f}: subgame config has no 'spot' name")
            if spot in configs:
                if configs[spot] != cfg:
                    raise ValueError(f"{f}: spot {spot!r} is already planned with a different config")
                continue
            configs[spot] = cfg
    return [JobSpec(spot, cfg, flop, solver_version) for spot, cfg in configs.items() for flop in flops]
