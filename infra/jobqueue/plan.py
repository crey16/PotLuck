"""Turn a subgame directory + flop list into job specs (the shard plan).

Mirrors what ``solver/run-m87f.sh`` iterates today: every ``<dir>/*.json``
subgame x every non-blank line of the flops file. Order is priority: the
caller passes the priority subgames first (as run-m87f.sh's two passes do),
and duplicates collapse via the idempotency key at enqueue time.
"""

from __future__ import annotations

from pathlib import Path
from typing import Sequence

from infra.jobqueue.spec import JobSpec


def plan_jobs(subgame_dirs: Sequence[Path], flops_file: Path, solver_version: str) -> list[JobSpec]:
    """One JobSpec per (subgame, flop), subgame dirs in the given order, files
    sorted by name within a dir, flops in file order. Blank lines and
    surrounding whitespace in the flops file are ignored. A subgame that
    appears in more than one dir is planned once (first occurrence wins)."""
    raise NotImplementedError(
        "TODO(human): read each *.json, key it by its 'spot', cross with the stripped flop lines"
    )
