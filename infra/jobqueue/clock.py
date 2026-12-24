"""Time source. Every lease/backoff decision reads time through a Clock so the
tests can drive it deterministically (see tests/fakes.py: FakeClock)."""

from __future__ import annotations

import time
from typing import Protocol


class Clock(Protocol):
    def now(self) -> float:
        """Seconds since an arbitrary epoch. Monotonic within one process."""
        ...


class SystemClock:
    """Wall-clock time. NOTE for multi-host backends: leases compared across
    machines need ONE authority for "now" (e.g. the database's ``now()``),
    not each worker's clock. See REVIEW_HINTS.md, "clocks"."""

    def now(self) -> float:
        return time.time()
