"""What ``solver_version`` means (DESIGN.md open question 3, decided here).

``solver@<16 hex>`` where the hex is a sha256 over the git object ids of
``HEAD:solver/src``, ``HEAD:solver/Cargo.toml`` and ``HEAD:solver/Cargo.lock``
(the lock pins ``postflop-solver``). Not ``HEAD:solver``: that tree also covers
the TypeScript analysis scripts and would mint a new version on every
unrelated edit.

If any of those paths has uncommitted changes the version gets ``-dirty``,
and the CLI refuses to enqueue it unless told ``--allow-dirty``: a dirty
version names no reproducible build.

What this does NOT prove: that the binary a worker runs was built from that
source. The worker therefore also records the binary's own sha256 in each
output's meta sidecar (``provenance.binary_sha256``), so a mismatch is at
least detectable after the fact.
"""

from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

VERSIONED_PATHS = ("solver/src", "solver/Cargo.toml", "solver/Cargo.lock")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def solver_version(repo: Path) -> str:
    ids = [_git(repo, "rev-parse", f"HEAD:{p}") for p in VERSIONED_PATHS]
    digest = hashlib.sha256("\n".join(ids).encode()).hexdigest()[:16]
    dirty = _git(repo, "status", "--porcelain", "--", *VERSIONED_PATHS)
    return f"solver@{digest}" + ("-dirty" if dirty else "")


def file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()
