"""The unit of work: one root-ev solve of one (subgame, flop)."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any, Mapping

# A subgame name becomes a directory name, so it is restricted to characters
# that cannot escape the result store (no "/", no "..").
_SUBGAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
# Three cards, rank then suit, e.g. "AcQcTd" -- the solver/flops.txt format.
_FLOP_RE = re.compile(r"^(?:[2-9TJQKA][cdhs]){3}$")


@dataclass(frozen=True)
class JobSpec:
    """Everything that determines a solve's OUTPUT, and nothing else.

    ``subgame``         -- the config's ``spot`` name, e.g. ``l1-sb-bb-p50-s975``.
                           Also the output sub-directory, as today.
    ``config``          -- the parsed subgame JSON (``solver/subgames-m87f/*.json``):
                           spot, level, oopPos, ipPos, oop, ip, pot, stack.
                           ``root-ev`` reads only oop/ip/pot/stack.
    ``flop``            -- e.g. ``AcQcTd``; one line of ``solver/flops.txt``.
    ``solver_version``  -- identifies the ``root-ev`` build (see version.py).
                           Two builds that could produce different EVs MUST have
                           different versions (DESIGN.md, "Idempotency key").
    """

    subgame: str
    config: Mapping[str, Any] = field(hash=False, compare=True)
    flop: str
    solver_version: str

    def __post_init__(self) -> None:
        if not _SUBGAME_RE.match(self.subgame) or ".." in self.subgame:
            raise ValueError(f"subgame name {self.subgame!r} is not a safe directory name")
        if not _FLOP_RE.match(self.flop):
            raise ValueError(f"flop {self.flop!r} is not three cards like 'AcQcTd'")
        cards = {self.flop[i : i + 2] for i in (0, 2, 4)}
        if len(cards) != 3:
            raise ValueError(f"flop {self.flop!r} repeats a card")
        if not self.solver_version:
            raise ValueError("solver_version is mandatory")

    def to_json(self) -> dict:
        """Plain-dict form, for storing in a database row."""
        return {
            "subgame": self.subgame,
            "config": dict(self.config),
            "flop": self.flop,
            "solver_version": self.solver_version,
        }

    @classmethod
    def from_json(cls, doc: Mapping[str, Any]) -> "JobSpec":
        return cls(doc["subgame"], dict(doc["config"]), doc["flop"], doc["solver_version"])


def canonical_json(value: Any) -> str:
    """Sorted keys, no whitespace, UTF-8-safe: the same value always encodes
    to the same string, whatever the key order or formatting of its source."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def idempotency_key(spec: JobSpec) -> str:
    """Return a stable hex digest of (canonical subgame config, flop, solver version).

    Identical for identical inputs across processes and machines; insensitive
    to JSON key order / whitespace in the config file; different whenever any
    of the three inputs differs. The three parts are encoded as one canonical
    JSON array, so no choice of strings can make two different triples collide
    by concatenation.
    """
    payload = canonical_json([dict(spec.config), spec.flop, spec.solver_version])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
