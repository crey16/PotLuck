"""The unit of work: one root-ev solve of one (subgame, flop)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping


@dataclass(frozen=True)
class JobSpec:
    """Everything that determines a solve's OUTPUT, and nothing else.

    ``subgame``         -- the config's ``spot`` name, e.g. ``l1-sb-bb-p50-s975``.
                           Also the output sub-directory, as today.
    ``config``          -- the parsed subgame JSON (``solver/subgames-m87f/*.json``):
                           spot, level, oopPos, ipPos, oop, ip, pot, stack.
                           ``root-ev`` reads only oop/ip/pot/stack.
    ``flop``            -- e.g. ``AcQcTd``; one line of ``solver/flops.txt``.
    ``solver_version``  -- identifies the ``root-ev`` binary: the git commit of
                           ``solver/`` plus a dirty flag, or a hash of the binary.
                           Two binaries that could produce different EVs MUST have
                           different versions (DESIGN.md, "Idempotency key").
    """

    subgame: str
    config: Mapping[str, Any] = field(hash=False, compare=True)
    flop: str
    solver_version: str


def idempotency_key(spec: JobSpec) -> str:
    """Return a stable hex digest of (canonical subgame config, flop, solver version).

    Must be: identical for identical inputs across processes and machines;
    insensitive to JSON key order / whitespace in the config file; different
    whenever any of the three inputs differs.
    """
    raise NotImplementedError(
        "TODO(human): sha256 over a CANONICAL encoding (sorted keys, fixed separators) of config + flop + solver_version"
    )
