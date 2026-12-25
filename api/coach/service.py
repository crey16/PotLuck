"""The coach explanation service behind ``POST /api/coach/explain`` (#58).

Plugs together #54 (engine client), #55 (facts and prompt), #56 (grounding)
and #57 (the ``coach_explanations`` cache, migration 0017).

## Order of checks (the route maps the outcomes to status codes)

1. ``engine.is_configured()`` is false: ``CoachUnavailable`` (503). This
   needs no network and runs **before any database access**, so production
   (no ``ENGINE_URL``, no 0017) touches nothing, and every caller gets the
   same answer whether or not the decision exists.
2. Owner check via ``api.play._fetch_decision_review``: a missing decision and
   someone else's decision raise the same ``HTTPException(404)``.
3. Cache hit: served as stored (``cached=True``), even if the engine is down.
4. ``verdict == "ungraded"``: the deterministic template, no engine call and
   no write (it is a pure function of the stored rows).
5. Otherwise generate, ground (one retry with a new seed, then the template),
   store, return. Any ``EngineFailure`` (down, timeout, busy, 4xx) is
   ``CoachUnavailable`` and **nothing is stored**: an outage is never cached.

## Cache rules

Key ``(decision_id, mode, PROMPT_VERSION, model)``, where ``model`` is
``ENGINE_MODEL`` (read per request) or ``DEFAULT_ENGINE_MODEL``. Changing the
prompt version or the model therefore invalidates old rows for free. Template
rows are stored and served and never upgraded: generation uses fixed seeds, so
a later retry would usually reproduce the same ungrounded text and spend two
engine calls on every view. A missing table (0017 not applied) or any
database error while *storing* is logged and the text is returned with
``cached=False``; it is never a 500.

## Time budget

The whole call (owner check, generate, retry, store) fits in
``LIVE_TIMEOUT_S`` (3 s) or ``REVIEW_TIMEOUT_S`` (8 s), counted from the start.
Each ``generate`` gets what is left minus ``STORE_RESERVE_S``. With less than
``MIN_GENERATE_S`` left the engine is not called: on the first attempt that is
``CoachUnavailable``; on the retry it is the template, *not* cached (a later
call with more time may get an LLM answer). Vercel stops a function at 10 s,
and 8 s plus auth and the database fits; keep it that way when the engine is
hosted.

## Connections

``api/db.py``'s pool has two connections, so **no connection is held across
the engine call**: read (owner, rows, cache lookup) and commit; generate with
no connection; then store on a fresh connection. Two tabs asking at once may
both generate (two engine calls), but the unique constraint keeps one row and
the loser returns the winner's text. A lock would hold a pooled connection for
up to 8 s, which costs more than a rare duplicate call.

## Not here

No streaming (SSE): grounding must see the whole reply before any of it is
shown, because a streamed wrong number cannot be taken back. No coach metrics:
the request-level series already cover this route, and coach-specific ones
wait until ``infra/metrics-contract.md`` is edited (#54 deferred its engine
metrics the same way). The one INFO log line per call carries the same data.
"""
from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

import psycopg
import psycopg.errors

from api.coach.engine import (
    LIVE_TIMEOUT_S,
    REVIEW_TIMEOUT_S,
    EngineClient,
    EngineError,
    EngineFailure,
    GenerateResult,
)
from api.coach.facts import DecisionFacts, facts_from_rows
from api.coach.grounding import ground, template_explanation
from api.coach.prompt import PROMPT_VERSION, build_messages, generation_params
from api.db import get_connection
from api.play import _fetch_decision_review

log = logging.getLogger("api.coach.service")

DEFAULT_ENGINE_MODEL = "smollm2-1.7b-instruct-q8"
MAX_MODEL_CHARS = 128  # matches the 0017 column check
STORE_RESERVE_S = 0.25
MIN_GENERATE_S = 0.3
BUDGET_S = {"live": LIVE_TIMEOUT_S, "review": REVIEW_TIMEOUT_S}


class CoachUnavailable(Exception):
    """No explanation can be produced right now; the route answers 503."""


class _BudgetExhausted(Exception):
    """Too little time left to call the engine at all."""


@dataclass(frozen=True)
class Explanation:
    text: str
    source: str  # "llm" | "llm_retry" | "template"
    cached: bool

    @property
    def ai(self) -> bool:
        return self.source != "template"


def engine_model() -> str:
    """``ENGINE_MODEL`` (trimmed, at most 128 chars) or the default."""
    model = (os.environ.get("ENGINE_MODEL") or "").strip()
    return model[:MAX_MODEL_CHARS] or DEFAULT_ENGINE_MODEL


# --------------------------------------------------------------------------
# Phase 1 and 3: the database. Module-level so tests can swap them.
# --------------------------------------------------------------------------

_LOOKUP_SQL = """
    select text, source from coach_explanations
    where decision_id = %s and user_id = %s and mode = %s
      and prompt_version = %s and model = %s
"""

_INSERT_SQL = """
    insert into coach_explanations
        (decision_id, user_id, mode, prompt_version, model, text, source)
    values (%s, %s, %s, %s, %s, %s, %s)
    on conflict on constraint coach_explanations_cache_key do nothing
    returning text, source
"""


def _read(
    decision_id: UUID, user_id: str, mode: str, model: str
) -> tuple[DecisionFacts, Explanation | None]:
    """Owner check (404), facts, cache lookup. Releases the connection."""
    with get_connection() as conn:
        with conn.cursor() as cur:
            decision_row, action_rows = _fetch_decision_review(cur, decision_id, user_id)
            facts = facts_from_rows(decision_row, action_rows)
            try:
                cur.execute(_LOOKUP_SQL, (decision_id, user_id, mode, PROMPT_VERSION, model))
                row = cur.fetchone()
            except psycopg.errors.UndefinedTable:
                conn.rollback()
                log.warning("coach_explanations table missing; serving without cache")
                return facts, None
        conn.commit()
    return facts, (Explanation(row[0], row[1], cached=True) if row else None)


def _store(
    facts: DecisionFacts, user_id: str, mode: str, model: str, text: str, source: str
) -> Explanation:
    """Insert, or return the row a concurrent request stored first."""
    fresh = Explanation(text, source, cached=False)
    key = (facts.decision_id, user_id, mode, PROMPT_VERSION, model)
    try:
        with get_connection() as conn:
            try:
                with conn.cursor() as cur:
                    cur.execute(_INSERT_SQL, (*key, text, source))
                    if cur.fetchone() is not None:
                        result = fresh
                    else:
                        cur.execute(_LOOKUP_SQL, key)
                        won = cur.fetchone()
                        result = Explanation(won[0], won[1], cached=True) if won else fresh
            except psycopg.Error:
                conn.rollback()
                raise
            conn.commit()
    except psycopg.Error as exc:
        # The explanation is still valid; failing to save it is not the
        # player's problem (0017 missing, decision deleted mid-request, pool).
        if isinstance(exc, psycopg.errors.UndefinedTable):
            log.warning("coach_explanations table missing; explanation not cached")
        else:
            log.warning("could not cache coach explanation: %s", type(exc).__name__)
        return fresh
    return result


# --------------------------------------------------------------------------
# The service
# --------------------------------------------------------------------------


def explain(
    decision_id: UUID,
    mode: str,
    user_id: str,
    engine: EngineClient,
    *,
    clock: Callable[[], float] = time.monotonic,
) -> Explanation:
    """See the module docstring. Raises ``CoachUnavailable`` or the 404."""
    if not engine.is_configured():
        raise CoachUnavailable

    start = clock()
    deadline = start + BUDGET_S[mode]
    model = engine_model()
    results: list[GenerateResult] = []

    facts, hit = _read(decision_id, user_id, mode, model)
    if hit is not None:
        result = hit
    elif facts.verdict == "ungraded":
        result = Explanation(template_explanation(facts, mode), "template", cached=False)
    else:
        def generate_fn(attempt: int) -> str:
            timeout = deadline - clock() - STORE_RESERVE_S
            if timeout < MIN_GENERATE_S:
                raise _BudgetExhausted
            reply = engine.generate(
                build_messages(facts, mode),
                **generation_params(mode, attempt=attempt),
                timeout=timeout,
            )
            results.append(reply)
            return reply.text

        try:
            text, source = ground(generate_fn, facts, mode)
        except EngineFailure as exc:
            if isinstance(exc, EngineError):
                # Our key or request is wrong, not a busy engine.
                log.error("coach engine rejected the request",
                          extra={"engine_status": exc.status})
            log.warning(
                "coach unavailable",
                extra={"decision_id": facts.decision_id, "mode": mode,
                       "attempts": len(results) + 1, "error": type(exc).__name__},
            )
            raise CoachUnavailable from None
        except _BudgetExhausted:
            if not results:
                raise CoachUnavailable from None
            # First reply was ungrounded and there is no time to retry. The
            # template is right, but don't freeze it: more time may do better.
            result = Explanation(template_explanation(facts, mode), "template", cached=False)
        else:
            result = _store(facts, user_id, mode, model, text, source)

    last = results[-1] if results else None
    log.info(
        "coach explanation",
        extra={
            "decision_id": facts.decision_id,
            "mode": mode,
            "source": result.source,
            "cached": result.cached,
            "attempts": len(results),
            "elapsed_s": round(clock() - start, 3),
            "prompt_tokens": last.prompt_tokens if last else None,
            "cached_tokens": last.cached_tokens if last else None,
            "generated_tokens": last.generated_tokens if last else None,
            "finish_reason": last.finish_reason if last else None,
        },
    )
    return result
