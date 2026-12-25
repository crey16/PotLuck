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
   store, return. A reply over ``MAX_TEXT_CHARS`` (the 0017 limit) counts as
   ungrounded. If the **first** call fails (``EngineFailure``: down, timeout,
   busy, 4xx, malformed) the result is ``CoachUnavailable`` and **nothing is
   stored**: an outage is never cached. If the first reply was ungrounded and
   the **retry** fails or has no time left, the template is served but not
   stored (a later call may get a grounded LLM answer).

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
call with more time may get an LLM answer). Pool waits count too: the read
waits at most what is left minus the time needed to generate and store
(``PoolTimeout`` there is ``CoachUnavailable``), and the store waits at most
what is left (``PoolTimeout`` there returns the text uncached). The budget
starts after auth, so a cold JWKS fetch is outside it, as on every route. Vercel stops a function at 10 s,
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
metrics the same way). The one INFO log line per call carries the same data;
``api/coach/logs.py`` makes it (and every ``api.coach.*`` line) print as JSON
on stderr in a real run, since nothing else in ``api/`` configures logging.

Known limitation: N identical requests arriving together make N engine calls
(one row is stored). A per-process in-flight dedupe could cap that at one.
"""
from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from uuid import UUID

import psycopg
import psycopg.errors
from psycopg_pool import PoolTimeout

from api.coach import logs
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
from api.db import get_pool
from api.play import _fetch_decision_review

logs.install()
log = logging.getLogger("api.coach.service")

DEFAULT_ENGINE_MODEL = "smollm2-1.7b-instruct-q8"
MAX_MODEL_CHARS = 128  # matches the 0017 column check
MAX_TEXT_CHARS = 4000  # matches the 0017 column check
STORE_RESERVE_S = 0.25
MIN_GENERATE_S = 0.3
MIN_DB_WAIT_S = 0.05
DB_TIMEOUT_S = 1.0  # default pool wait when no budget is given
BUDGET_S = {"live": LIVE_TIMEOUT_S, "review": REVIEW_TIMEOUT_S}


class CoachUnavailable(Exception):
    """No explanation can be produced right now; the route answers 503."""


class _BudgetExhausted(Exception):
    """Too little time left to call the engine at all."""


class _RetryFailed(Exception):
    """The grounding retry raised; ``cause`` is the engine or budget error."""

    def __init__(self, cause: Exception) -> None:
        super().__init__(type(cause).__name__)
        self.cause = cause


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


@contextmanager
def get_connection(timeout: float = DB_TIMEOUT_S) -> Iterator[psycopg.Connection]:
    """``api.db.get_connection`` with a bounded pool wait (``PoolTimeout``)."""
    with get_pool().connection(timeout=timeout) as conn:
        conn.autocommit = False
        yield conn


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
    decision_id: UUID, user_id: str, mode: str, model: str, *, timeout: float = DB_TIMEOUT_S
) -> tuple[DecisionFacts, Explanation | None]:
    """Owner check (404), facts, cache lookup. Releases the connection."""
    with get_connection(timeout) as conn:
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
    facts: DecisionFacts, user_id: str, mode: str, model: str, text: str, source: str,
    *, timeout: float = DB_TIMEOUT_S,
) -> Explanation:
    """Insert, or return the row a concurrent request stored first."""
    fresh = Explanation(text, source, cached=False)
    key = (facts.decision_id, user_id, mode, PROMPT_VERSION, model)
    try:
        with get_connection(timeout) as conn:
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
        # player's problem (0017 missing, decision deleted mid-request, no
        # pool connection within the budget: PoolTimeout is a psycopg.Error).
        if isinstance(exc, psycopg.errors.UndefinedTable):
            log.warning("coach_explanations table missing; explanation not cached")
        else:
            log.warning("could not cache coach explanation",
                        extra={"error": type(exc).__name__})
        return fresh
    return result


# --------------------------------------------------------------------------
# The service
# --------------------------------------------------------------------------


def _log_engine_error(exc: EngineFailure) -> None:
    """ERROR for problems on our side or a broken engine, not a busy one."""
    if not isinstance(exc, EngineError):
        return
    if exc.status is not None and 400 <= exc.status < 500:
        message = "coach engine rejected the request"  # our key or request
    elif exc.status is None:
        message = "coach could not encode the engine request"
    else:
        message = "coach engine reply malformed"  # bad JSON, wrong shape, too large
    log.error(message, extra={"engine_status": exc.status})


def explain(
    decision_id: UUID,
    mode: str,
    user_id: str,
    engine: EngineClient,
    *,
    clock: Callable[[], float] = time.monotonic,
    request_id: str | None = None,
) -> Explanation:
    """See the module docstring. Raises ``CoachUnavailable`` or the 404."""
    if not engine.is_configured():
        raise CoachUnavailable

    start = clock()
    deadline = start + BUDGET_S[mode]
    model = engine_model()
    results: list[GenerateResult] = []

    def db_wait(reserve: float = 0.0) -> float:
        return max(MIN_DB_WAIT_S, deadline - clock() - reserve)

    try:
        facts, hit = _read(decision_id, user_id, mode, model,
                           timeout=db_wait(MIN_GENERATE_S + STORE_RESERVE_S))
    except PoolTimeout:
        log.warning("coach unavailable", extra={"mode": mode, "error": "PoolTimeout",
                                                "rid": request_id})
        raise CoachUnavailable from None

    if hit is not None:
        result = hit
    elif facts.verdict == "ungraded":
        result = Explanation(template_explanation(facts, mode), "template", cached=False)
    else:
        def generate_once(attempt: int) -> str:
            timeout = deadline - clock() - STORE_RESERVE_S
            if timeout < MIN_GENERATE_S:
                raise _BudgetExhausted
            reply = engine.generate(
                build_messages(facts, mode),
                **generation_params(mode, attempt=attempt),
                timeout=timeout,
            )
            results.append(reply)
            if len(reply.text) > MAX_TEXT_CHARS:
                # Cannot be stored (0017 check) and no real reply is this
                # long: treat it as ungrounded, so retry, then template.
                log.warning("coach reply too long",
                            extra={"decision_id": facts.decision_id, "chars": len(reply.text)})
                return ""
            return reply.text

        def generate_fn(attempt: int) -> str:
            try:
                return generate_once(attempt)
            except (EngineFailure, _BudgetExhausted) as exc:
                if attempt == 0:
                    raise
                raise _RetryFailed(exc) from exc

        try:
            text, source = ground(generate_fn, facts, mode)
        except EngineFailure as exc:
            _log_engine_error(exc)
            log.warning(
                "coach unavailable",
                extra={"decision_id": facts.decision_id, "mode": mode, "rid": request_id,
                       "attempts": len(results) + 1, "error": type(exc).__name__},
            )
            raise CoachUnavailable from None
        except _BudgetExhausted:
            log.warning(
                "coach unavailable",
                extra={"decision_id": facts.decision_id, "mode": mode, "rid": request_id,
                       "attempts": 0, "error": "BudgetExhausted"},
            )
            raise CoachUnavailable from None
        except _RetryFailed as failed:
            # The first reply was ungrounded and the retry failed or had no
            # time. The template is correct, so serve it, but don't cache it:
            # a later call may well get a grounded LLM answer.
            if isinstance(failed.cause, EngineFailure):
                _log_engine_error(failed.cause)
            result = Explanation(template_explanation(facts, mode), "template", cached=False)
        else:
            result = _store(facts, user_id, mode, model, text, source, timeout=db_wait())

    last = results[-1] if results else None
    log.info(
        "coach explanation",
        extra={
            "rid": request_id,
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
