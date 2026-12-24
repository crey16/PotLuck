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

Write order (see REVIEW_HINTS.md, "Ordering and durability"): the output is
written first and the meta second, each atomically. The META is authoritative:
an output counts only when the meta exists, names this job's key, and its
sha256 matches the bytes on disk. A crash between the two writes therefore
reads as "not done" -- the safe direction.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import logging
import math
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Optional, Protocol

from infra.jobqueue.spec import JobSpec, idempotency_key

log = logging.getLogger(__name__)

META_SUFFIX = ".ev.meta.json"
EV_SUFFIX = ".ev.json"


class InvalidOutput(ValueError):
    """Solver output failed validation. The job must be nacked, never acked."""


@dataclass(frozen=True)
class ResultRecord:
    key: str            # idempotency key of the job that produced it
    sha256: str         # hex digest of the .ev.json bytes
    size: int
    path: str           # where the .ev.json lives, relative to the store root

    def to_json(self) -> dict:
        return {"key": self.key, "sha256": self.sha256, "size": self.size, "path": self.path}

    @classmethod
    def from_json(cls, doc: Mapping[str, Any]) -> "ResultRecord":
        return cls(doc["key"], doc["sha256"], int(doc["size"]), doc["path"])


def _is_number(x: Any) -> bool:
    # bool is a subclass of int in Python; a JSON true is not a number here.
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _finite(x: Any) -> bool:
    return _is_number(x) and math.isfinite(x)


def validate_root_ev_output(data: bytes, spec: JobSpec) -> None:
    """Raise InvalidOutput unless ``data`` is a complete, self-consistent
    ``root-ev`` output for ``spec``.

    Shape written by solver/src/bin/root-ev.rs:
    ``{"flop", "pot", "stack", "exploitability", "players": [{hands, ev, weight} x2]}``.
    Checks: parses as JSON; flop/pot/stack match the spec; exploitability is a
    finite number; exactly two players; hands/ev/weight equal length and
    non-empty; every hand a string; every number finite.

    Deliberately NOT checked: whether exploitability met the 0.3%-of-pot target
    (DESIGN.md open question 7, decided in EXPLAINER.md).
    """
    try:
        doc = json.loads(data)
    except (ValueError, UnicodeDecodeError) as exc:  # JSONDecodeError is a ValueError
        raise InvalidOutput(f"not valid JSON: {exc}") from None
    if not isinstance(doc, dict):
        raise InvalidOutput("top level is not a JSON object")

    if doc.get("flop") != spec.flop:
        raise InvalidOutput(f"flop is {doc.get('flop')!r}, job is {spec.flop!r}")
    for field_name in ("pot", "stack"):
        got, want = doc.get(field_name), spec.config.get(field_name)
        if not _is_number(got) or got != want:
            raise InvalidOutput(f"{field_name} is {got!r}, subgame config says {want!r}")
    if not _finite(doc.get("exploitability")):
        raise InvalidOutput(f"exploitability is {doc.get('exploitability')!r}, not a finite number")

    players = doc.get("players")
    if not isinstance(players, list) or len(players) != 2:
        raise InvalidOutput("expected exactly two players")
    for i, p in enumerate(players):
        if not isinstance(p, dict):
            raise InvalidOutput(f"player {i} is not an object")
        hands, ev, weight = p.get("hands"), p.get("ev"), p.get("weight")
        if not all(isinstance(a, list) for a in (hands, ev, weight)):
            raise InvalidOutput(f"player {i} is missing hands/ev/weight arrays")
        if not hands:
            raise InvalidOutput(f"player {i} has an empty range")
        if not (len(hands) == len(ev) == len(weight)):
            raise InvalidOutput(
                f"player {i} arrays disagree: {len(hands)} hands, {len(ev)} ev, {len(weight)} weight"
            )
        if not all(isinstance(h, str) for h in hands):
            raise InvalidOutput(f"player {i} has a non-string hand")
        if not all(_finite(x) for x in ev) or not all(_finite(x) for x in weight):
            raise InvalidOutput(f"player {i} has a non-finite ev or weight")


class ResultStore(Protocol):
    def put(self, spec: JobSpec, data: bytes, provenance: Optional[Mapping[str, Any]] = None) -> ResultRecord:
        """Validate, then durably and atomically store. Idempotent: storing the
        same bytes for the same key again returns an equal record and leaves
        exactly one output. ``provenance`` is informational metadata kept
        beside the output; it never affects validity. Raises InvalidOutput."""
        ...

    def get(self, spec: JobSpec) -> Optional[ResultRecord]:
        """The record for a VALID stored output, or None (missing or corrupt)."""
        ...

    def has_valid(self, spec: JobSpec) -> bool:
        ...

    def count_valid(self, specs: Iterable[JobSpec]) -> int:
        """How many of ``specs`` have a valid output. THIS is the completion number."""
        ...


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _atomic_write(path: Path, data: bytes) -> None:
    """Temp file in the SAME directory -> fsync -> os.replace. The rename is
    atomic only within one filesystem, which is why the temp file is a sibling
    and never in /tmp. The ``.tmp.`` infix means it never matches ``*.ev.json``."""
    tmp = path.with_name(f".{path.name}.tmp.{os.getpid()}.{time.monotonic_ns()}")
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    finally:
        with contextlib.suppress(FileNotFoundError):
            tmp.unlink()


class FilesystemResultStore:
    """Stores outputs on a local (or mounted) filesystem.

    ``put`` never leaves a partial ``.ev.json`` at its final path, even if the
    process is killed mid-write -- today's ``root-ev`` does exactly that
    (``File::create`` + ``write_all`` at the final path), which is why the
    worker never lets the solver write here directly.

    Concurrency: two workers can legitimately ``put`` the same job at once (a
    slow worker whose lease expired, and the worker that re-claimed it). An
    exclusive ``flock`` per output serialises them, and the FIRST valid output
    wins -- the second put returns the stored record unchanged. ``flock`` is
    reliable on a local filesystem; on a network volume shared across hosts it
    may not be (see EXPLAINER.md, "What can go wrong").
    """

    def __init__(self, root: Path) -> None:
        self.root = Path(root)

    # --- paths ---------------------------------------------------------------

    def path_for(self, spec: JobSpec) -> Path:
        return self.root / spec.subgame / f"{spec.flop}{EV_SUFFIX}"

    def meta_path_for(self, spec: JobSpec) -> Path:
        return self.root / spec.subgame / f"{spec.flop}{META_SUFFIX}"

    def _relpath(self, spec: JobSpec) -> str:
        return f"{spec.subgame}/{spec.flop}{EV_SUFFIX}"

    @contextlib.contextmanager
    def _locked(self, spec: JobSpec) -> Iterator[None]:
        d = self.root / spec.subgame
        d.mkdir(parents=True, exist_ok=True)
        lock_path = d / f".{spec.flop}.lock"
        with open(lock_path, "a") as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)

    # --- write ---------------------------------------------------------------

    def put(self, spec: JobSpec, data: bytes, provenance: Optional[Mapping[str, Any]] = None) -> ResultRecord:
        """Validate -> lock -> (already stored? return it) -> move aside any
        invalid or foreign file -> write output atomically -> write meta
        atomically -> fsync the directory.

        ``provenance`` is extra, informational metadata recorded in the meta
        sidecar (e.g. the solver binary's sha256 and the host). It never
        affects validity.
        """
        validate_root_ev_output(data, spec)
        key = idempotency_key(spec)
        sha = hashlib.sha256(data).hexdigest()

        with self._locked(spec):
            existing = self.get(spec)
            if existing is not None:
                if existing.sha256 != sha:
                    # Nondeterministic solver output (rayon reduction order can
                    # do this). First valid write wins; say so.
                    log.warning(
                        "put %s/%s: a different valid output is already stored (sha %s, new %s); keeping the first",
                        spec.subgame, spec.flop, existing.sha256[:12], sha[:12],
                    )
                return existing

            path, meta = self.path_for(spec), self.meta_path_for(spec)
            self._move_aside(path, meta)
            _atomic_write(path, data)
            meta_doc = {
                "key": key,
                "sha256": sha,
                "size": len(data),
                "solver_version": spec.solver_version,
                "subgame": spec.subgame,
                "flop": spec.flop,
                "written_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }
            if provenance:
                meta_doc["provenance"] = dict(provenance)
            _atomic_write(meta, (json.dumps(meta_doc, sort_keys=True, indent=2) + "\n").encode())
            _fsync_dir(path.parent)

        return ResultRecord(key=key, sha256=sha, size=len(data), path=self._relpath(spec))

    def _move_aside(self, path: Path, meta: Path) -> None:
        """Keep, never delete, whatever is at the final path but is not a
        valid output for this key: a truncated file, a file with no meta, or
        another solver version's output. The new names do not match
        ``*.ev.json``, so they can never be counted."""
        stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        for p in (path, meta):
            if p.exists():
                aside = p.with_name(f"{p.name}.displaced-{stamp}-{os.getpid()}")
                os.replace(p, aside)
                log.warning("moved aside %s -> %s (not a valid output for this job)", p, aside.name)

    # --- read ----------------------------------------------------------------

    def get(self, spec: JobSpec) -> Optional[ResultRecord]:
        """Re-validates on every read: the meta must exist and name this job's
        key, the bytes must hash to the meta's sha256, and the bytes must pass
        ``validate_root_ev_output``. Anything else is None."""
        path, meta = self.path_for(spec), self.meta_path_for(spec)
        try:
            meta_doc = json.loads(meta.read_bytes())
            data = path.read_bytes()
        except (OSError, ValueError):
            return None
        if not isinstance(meta_doc, dict):
            return None
        key = idempotency_key(spec)
        sha = hashlib.sha256(data).hexdigest()
        if meta_doc.get("key") != key or meta_doc.get("sha256") != sha or meta_doc.get("size") != len(data):
            return None
        try:
            validate_root_ev_output(data, spec)
        except InvalidOutput:
            return None
        return ResultRecord(key=key, sha256=sha, size=len(data), path=self._relpath(spec))

    def has_valid(self, spec: JobSpec) -> bool:
        return self.get(spec) is not None

    def count_valid(self, specs: Iterable[JobSpec]) -> int:
        return sum(1 for s in specs if self.has_valid(s))
