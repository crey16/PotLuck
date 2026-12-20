"""Result store: where validated solver outputs land, and the ONLY source of
truth for completion.

Completion is a count of VALID outputs, never an exit status and never the
queue's DONE count (docs/14, docs/16 "completion is a count"). A file that
exists but is truncated, unparsable, or describes a different flop/pot/stack
than its job is not an output.

Layout stays compatible with today's consumers (``solver/accuracy.ts``,
``solver/preflop/evtable.ts`` read ``<root>/<spot>/<flop>.ev.json``)::

    <root>/<subgame>/<flop>.ev.json        the solver's bytes, unmodified
    <root>/<subgame>/<flop>.ev.meta.json   provenance: key, sha256, solver_version, size
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional, Protocol

from infra.jobqueue.spec import JobSpec


class InvalidOutput(ValueError):
    """Solver output failed validation. The job must be nacked, never acked."""


@dataclass(frozen=True)
class ResultRecord:
    key: str            # idempotency key of the job that produced it
    sha256: str         # hex digest of the .ev.json bytes
    size: int
    path: str           # where the .ev.json lives (store-relative or absolute)


def validate_root_ev_output(data: bytes, spec: JobSpec) -> None:
    """Raise InvalidOutput unless ``data`` is a complete, self-consistent
    ``root-ev`` output for ``spec``.

    Shape written by solver/src/bin/root-ev.rs:
    ``{"flop", "pot", "stack", "exploitability", "players": [{hands, ev, weight} x2]}``.
    At minimum: parses as JSON; flop/pot/stack match the spec; exactly two
    players; hands/ev/weight equal length and non-empty; every number finite.
    """
    raise NotImplementedError(
        "TODO(human): json.loads, compare flop/pot/stack to spec, check 2 players with aligned non-empty finite arrays"
    )


class ResultStore(Protocol):
    def put(self, spec: JobSpec, data: bytes) -> ResultRecord:
        """Validate, then durably and atomically store. Idempotent: storing the
        same bytes for the same key again returns an equal record and leaves
        exactly one output. Raises InvalidOutput."""
        ...

    def get(self, spec: JobSpec) -> Optional[ResultRecord]:
        """The record for a VALID stored output, or None (missing or corrupt)."""
        ...

    def has_valid(self, spec: JobSpec) -> bool:
        ...

    def count_valid(self, specs: Iterable[JobSpec]) -> int:
        """How many of ``specs`` have a valid output. THIS is the completion number."""
        ...


class FilesystemResultStore:
    """Stores outputs on a local (or mounted) filesystem.

    ``put`` must never leave a partial ``.ev.json`` at its final path, even if
    the process is killed mid-write -- today's ``root-ev`` does exactly that
    (``File::create`` + ``write_all`` at the final path) and
    ``run-subgames.sh`` then skips the truncated file as done forever.
    """

    def __init__(self, root: Path) -> None:
        self.root = Path(root)
        # TODO(human): anything else the store needs. Constructor deliberately does not raise.

    def path_for(self, spec: JobSpec) -> Path:
        raise NotImplementedError("TODO(human): root / spec.subgame / f'{spec.flop}.ev.json'")

    def put(self, spec: JobSpec, data: bytes) -> ResultRecord:
        raise NotImplementedError("TODO(human): validate -> temp file in SAME dir -> fsync -> os.replace -> fsync dir -> meta")

    def get(self, spec: JobSpec) -> Optional[ResultRecord]:
        raise NotImplementedError("TODO(human): re-validate on read; meta must match bytes' sha256 and key")

    def has_valid(self, spec: JobSpec) -> bool:
        raise NotImplementedError("TODO(human): get(spec) is not None")

    def count_valid(self, specs: Iterable[JobSpec]) -> int:
        raise NotImplementedError("TODO(human): count specs with a valid output; temp files and corrupt files count 0")
