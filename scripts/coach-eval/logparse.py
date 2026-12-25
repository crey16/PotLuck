"""Join API log lines to eval calls (Plan D5).

The API writes one JSON object per line on stderr for every ``api.coach.*``
record (``api/coach/logs.py``); uvicorn's own lines are plain text and are
skipped. ``coach explanation`` and ``coach unavailable`` carry the request
id (``rid``), which the harness sets per call with ``x-request-id``.
``coach grounding failed`` has no rid, only ``decision_id``: because the
harness makes calls strictly one at a time, the failures logged since the
previous call belong to the next ``coach explanation`` line for the same
decision.
"""
from __future__ import annotations

import json
from collections.abc import Iterable
from pathlib import Path

EXPLANATION = "coach explanation"
UNAVAILABLE = "coach unavailable"
GROUNDING_FAILED = "coach grounding failed"
_KEEP = {EXPLANATION, UNAVAILABLE, GROUNDING_FAILED}


def parse_lines(lines: Iterable[str]) -> list[dict]:
    events = []
    for raw in lines:
        raw = raw.strip()
        if not raw.startswith("{"):
            continue
        try:
            event = json.loads(raw)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("msg") in _KEEP:
            events.append(event)
    return events


def read_events(path: Path) -> list[dict]:
    if not Path(path).exists():
        return []
    with open(path, encoding="utf8", errors="replace") as handle:
        return parse_lines(handle)


def join(calls: list[dict], events: list[dict]) -> dict[str, dict]:
    """``{rid: {explanation, unavailable, grounding_failures}}`` for every call."""
    out = {c["rid"]: {"explanation": None, "unavailable": None, "grounding_failures": []}
           for c in calls}
    pending: dict[str, list[dict]] = {}
    for event in events:
        msg = event["msg"]
        if msg == GROUNDING_FAILED:
            pending.setdefault(str(event.get("decision_id")), []).append(event)
            continue
        rid = event.get("rid")
        failures = pending.pop(str(event.get("decision_id")), [])
        if rid not in out:
            continue
        key = "explanation" if msg == EXPLANATION else "unavailable"
        out[rid][key] = event
        out[rid]["grounding_failures"].extend(failures)
    return out
