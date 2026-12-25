"""Structured logging for the coach (``api.coach.*`` loggers).

Nothing in ``api/`` configures :mod:`logging`, so without this module Python's
last-resort handler would drop every INFO line and print warnings without
their ``extra=`` fields. #61 counts outcomes and cache hits from the
``coach explanation`` line, so the coach installs its own handler.

The handler is attached to the ``api.coach`` logger **only**: the root logger
and every other module are left as they are. It writes one JSON object per
line to stderr (stdout carries the ``api.request`` perf lines that
``scripts/perf-baseline.ts`` parses)::

    {"ts":"2026-12-25T10:00:00.123Z","level":"INFO","logger":"api.coach.service",
     "msg":"coach explanation","decision_id":"…","source":"llm","cached":false,…}

Every ``extra=`` field is included, so callers must only pass safe values: the
coach never logs the prompt, the model text, the user id or the engine key.

``propagate`` stays on so pytest's ``caplog`` (and any root handler a deploy
adds later) still sees the records. If a root handler is ever configured,
coach lines would print twice; set ``propagate = False`` on ``api.coach`` then.
"""
from __future__ import annotations

import json
import logging
import sys
import time

MARKER = "_potluck_coach_json"

# Attributes every LogRecord has; anything else came from ``extra=``.
_STANDARD = frozenset(vars(logging.makeLogRecord({}))) | {"message", "asctime", "taskName"}


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        ms = int(record.msecs)
        event = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(record.created)) + f".{ms:03d}Z",
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key, value in vars(record).items():
            if key not in _STANDARD and key not in event:
                event[key] = value
        if record.exc_info:
            event["exc"] = record.exc_info[0].__name__ if record.exc_info[0] else None
        return json.dumps(event, default=str, separators=(",", ":"), ensure_ascii=True)


def install() -> logging.Logger:
    """Attach the JSON handler to ``api.coach`` once. Idempotent."""
    logger = logging.getLogger("api.coach")
    if not any(getattr(h, MARKER, False) for h in logger.handlers):
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(JsonFormatter())
        handler.setLevel(logging.INFO)
        setattr(handler, MARKER, True)
        logger.addHandler(handler)
    if logger.level == logging.NOTSET:
        logger.setLevel(logging.INFO)
    return logger
