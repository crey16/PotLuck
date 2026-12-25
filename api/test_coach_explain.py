"""Tests for ``POST /api/coach/explain`` (issue #58).

Two layers, house style:

* The unit layer always runs (CI included). The engine is the real HTTP
  ``FakeEngine`` from ``api/coach/testing.py`` behind a real ``EngineClient``;
  the database is a dict-backed ``FakeStore`` swapped in for
  ``service._read`` / ``service._store``, or a scripted fake connection where
  the real ``_read`` / ``_store`` SQL handling is under test.
* The DB layer runs only when ``POTLUCK_COACH_DB_URL`` points at the LOCAL
  Supabase stack (it refuses any other host) with 0017 applied::

      POTLUCK_COACH_DB_URL=postgresql://postgres:postgres@127.0.0.1:54322/postgres \\
          .venv/bin/python -m pytest api/test_coach_explain.py -q
"""
from __future__ import annotations

import copy
import logging
import json
import os
import subprocess
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from urllib.parse import urlsplit

import psycopg
import psycopg.errors
import psycopg.types.json
import psycopg_pool
import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from api.coach import service
from api.coach.engine import LIVE_TIMEOUT_S, EngineClient, get_engine_client
from api.coach.facts import facts_from_rows
from api.coach.grounding import template_explanation
from api.coach.prompt import PROMPT_VERSION, SYSTEM_PROMPT, build_messages, generation_params
from api.coach.routes import router
from api.coach.service import DEFAULT_ENGINE_MODEL, Explanation, engine_model
from api.coach.testing import FakeEngine, FakeResponse
from api.deps import current_user_id

KEY = "sk-test-DO-NOT-LEAK-58"
USER = "aaaaaaaa-0000-4000-8000-000000000001"
OTHER = "bbbbbbbb-0000-4000-8000-000000000002"
DECISION = "11111111-2222-4333-8444-555555555555"
UNGRADED = "11111111-2222-4333-8444-666666666666"
UNKNOWN = "99999999-2222-4333-8444-555555555555"

GOOD = " Folding costs 2bb compared with calling."
GOOD_2 = " Calling with 54.1% equity beats folding, which costs 2bb."
BAD = " Folding costs 0.4bb here."  # 0.4 is not a fact


def _action(code, ordinal, label, kind, amount, freq, loss, chosen):
    return {
        "action_code": code,
        "ordinal": ordinal,
        "action_label": label,
        "action_kind": kind,
        "amount_bb": amount,
        "frequency": freq,
        "ev_bb": None,
        "ev_loss_bb": loss,
        "is_chosen": chosen,
    }


# Solver flop, BB facing 1.8bb into 5.5bb, folded a 54% equity pair: a blunder
# costing 2bb (fixture A of api/test_coach_prompt.py with Fold chosen).
ROW = {
    "id": DECISION,
    "street": "flop",
    "board_cards": ["Kd", "7h", "2s"],
    "hand_class": "one_pair",
    "board_texture": "unpaired_rainbow_disconnected",
    "position": "BB",
    "action_context": {"pot_bb": 7.3, "to_call_bb": 1.8, "equity": 0.541176},
    "verdict": "blunder",
    "grading_source": "solver",
    "alternatives_complete": True,
}
ACTIONS = [
    _action("F", 0, "Fold", "fold", None, 0.0, 2.0, True),
    _action("C", 1, "Call", "call", None, 0.58431373, 0.0, False),
    _action("R45", 2, "Raise to 4.5bb", "raise", 4.5, 0.41568627, 0.0, False),
]
ROW_UNGRADED = {
    "id": UNGRADED,
    "street": "turn",
    "board_cards": ["Kd", "7h", "2s", "4d"],
    "hand_class": "one_pair",
    "board_texture": "unpaired_two-tone_disconnected",
    "position": "BB",
    "action_context": {},
    "verdict": "ungraded",
    "grading_source": "ungraded",
    "alternatives_complete": True,
}
ACTIONS_UNGRADED = [
    _action("X", 0, "Check", "check", None, 0.6, 0.0, True),
    _action("B33", 1, "Bet to 3.3bb", "bet", 3.3, 0.4, 0.25, False),
]

FACTS = facts_from_rows(copy.deepcopy(ROW), copy.deepcopy(ACTIONS))
FACTS_UNGRADED = facts_from_rows(copy.deepcopy(ROW_UNGRADED), copy.deepcopy(ACTIONS_UNGRADED))


# --------------------------------------------------------------------------
# Scaffolding
# --------------------------------------------------------------------------


class FakeStore:
    """Stands in for phases 1 and 3. Enforces owner + the unique cache key."""

    def __init__(self) -> None:
        self.facts = {(DECISION, USER): FACTS, (UNGRADED, USER): FACTS_UNGRADED}
        self.rows: dict[tuple, tuple[str, str]] = {}
        self.reads = 0
        self.writes = 0
        self.on_read = None  # optional hook, e.g. to advance a fake clock

    def seed(self, text, source, *, decision=DECISION, mode="live",
             prompt_version=PROMPT_VERSION, model=None) -> None:
        self.rows[(decision, mode, prompt_version, model or engine_model())] = (text, source)

    def read(self, decision_id, user_id, mode, model, timeout=None):
        self.reads += 1
        if self.on_read:
            self.on_read()
        facts = self.facts.get((str(decision_id), user_id))
        if facts is None:
            raise HTTPException(404, "play decision not found")
        hit = self.rows.get((str(decision_id), mode, service.PROMPT_VERSION, model))
        return facts, (Explanation(hit[0], hit[1], cached=True) if hit else None)

    def store(self, facts, user_id, mode, model, text, source, timeout=None):
        key = (facts.decision_id, mode, service.PROMPT_VERSION, model)
        if key in self.rows:
            won = self.rows[key]
            return Explanation(won[0], won[1], cached=True)
        self.writes += 1
        self.rows[key] = (text, source)
        return Explanation(text, source, cached=False)


@pytest.fixture
def fake():
    with FakeEngine(api_key=KEY) as fe:
        yield fe


@pytest.fixture
def engine(fake):
    return EngineClient(fake.url, KEY)


@pytest.fixture
def store(monkeypatch):
    monkeypatch.delenv("ENGINE_MODEL", raising=False)
    s = FakeStore()
    monkeypatch.setattr(service, "_read", s.read)
    monkeypatch.setattr(service, "_store", s.store)
    return s


def _app(engine_client, *, signed_in=True, user=USER) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    if signed_in:
        app.dependency_overrides[current_user_id] = lambda: user
    app.dependency_overrides[get_engine_client] = lambda: engine_client
    return TestClient(app)


def _post(engine_client, decision=DECISION, mode="live", **kw):
    return _app(engine_client, **kw).post(
        "/api/coach/explain", json={"decision_id": decision, "mode": mode}
    )


def _generates(fe):
    return [r for r in fe.requests if r.path == "/generate"]


# --------------------------------------------------------------------------
# 1. Validation and auth
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    [
        {"decision_id": DECISION, "mode": "replay"},
        {"decision_id": "not-a-uuid", "mode": "live"},
        {"decision_id": DECISION, "mode": "live", "user_id": OTHER},
        {"decision_id": DECISION},
        {"mode": "live"},
    ],
)
def test_invalid_body_is_422_and_touches_nothing(body, engine, fake, store) -> None:
    resp = _app(engine).post("/api/coach/explain", json=body)
    assert resp.status_code == 422
    assert store.reads == 0 and fake.requests == []


def test_no_token_is_401(engine, fake, store) -> None:
    resp = _post(engine, signed_in=False)
    assert resp.status_code == 401
    assert store.reads == 0 and fake.requests == []


# --------------------------------------------------------------------------
# 2. Unconfigured engine: 503 before any DB access
# --------------------------------------------------------------------------


def test_unconfigured_is_503_before_any_db_and_leaks_nothing(store) -> None:
    off = EngineClient(None, None)
    a = _post(off, DECISION)
    b = _post(off, UNKNOWN)
    assert a.status_code == b.status_code == 503
    assert a.json() == b.json() == {"reason": "coach_unavailable"}
    assert a.headers["cache-control"] == "no-store"
    assert store.reads == 0


# --------------------------------------------------------------------------
# 3. Owner check
# --------------------------------------------------------------------------


def test_not_owner_and_unknown_are_identical_404s(engine, fake, store) -> None:
    theirs = _post(engine, DECISION, user=OTHER)
    missing = _post(engine, UNKNOWN)
    assert theirs.status_code == missing.status_code == 404
    assert theirs.json() == missing.json()
    assert fake.requests == []


# --------------------------------------------------------------------------
# 4-6. Generate, ground, retry, template
# --------------------------------------------------------------------------


def test_grounded_first_try(engine, fake, store) -> None:
    fake.queue(FakeResponse.ok(text=GOOD))
    resp = _post(engine)
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store"
    assert resp.json() == {
        "text": GOOD.strip(), "source": "llm", "ai": True, "cached": False,
    }
    (req,) = _generates(fake)
    params = generation_params("live", attempt=0)
    assert req.json["seed"] == 0
    assert req.json["max_tokens"] == params["max_tokens"]
    assert req.json["messages"] == build_messages(FACTS, "live")
    assert store.rows == {
        (DECISION, "live", PROMPT_VERSION, DEFAULT_ENGINE_MODEL): (GOOD.strip(), "llm")
    }


def test_ungrounded_then_grounded_retry(engine, fake, store) -> None:
    fake.queue(FakeResponse.ok(text=BAD), FakeResponse.ok(text=GOOD))
    resp = _post(engine, mode="review")
    assert resp.status_code == 200
    assert resp.json()["source"] == "llm_retry"
    assert resp.json()["ai"] is True
    assert [r.json["seed"] for r in _generates(fake)] == [0, 1]
    assert [r.json["max_tokens"] for r in _generates(fake)] == [
        generation_params("review")["max_tokens"]
    ] * 2
    assert list(store.rows.values()) == [(GOOD.strip(), "llm_retry")]


def test_ungrounded_twice_falls_back_to_stored_template(engine, fake, store) -> None:
    fake.queue(FakeResponse.ok(text=BAD), FakeResponse.ok(text=BAD))
    resp = _post(engine)
    assert resp.status_code == 200
    expected = template_explanation(FACTS, "live")
    assert resp.json() == {"text": expected, "source": "template", "ai": False, "cached": False}
    assert len(_generates(fake)) == 2
    assert list(store.rows.values()) == [(expected, "template")]


# --------------------------------------------------------------------------
# 7-8. Engine failures: 503, nothing stored
# --------------------------------------------------------------------------


def test_engine_refused_is_503_and_nothing_stored(engine, fake, store) -> None:
    fake.stop()
    resp = _post(engine)
    assert resp.status_code == 503
    assert resp.json() == {"reason": "coach_unavailable"}
    assert resp.headers["cache-control"] == "no-store"
    assert store.writes == 0


def test_engine_busy_503_is_503_and_nothing_stored(engine, fake, store) -> None:
    fake.queue(FakeResponse.error(503, "busy, try again later"))
    resp = _post(engine)
    assert resp.status_code == 503
    assert resp.json() == {"reason": "coach_unavailable"}
    assert store.writes == 0


def test_engine_4xx_is_503_logged_as_error(engine, fake, store, caplog) -> None:
    fake.queue(FakeResponse.error(400, "bad request"))
    with caplog.at_level(logging.INFO, logger="api.coach.service"):
        resp = _post(engine)
    assert resp.status_code == 503
    assert store.writes == 0
    errors = [r for r in caplog.records if r.name == "api.coach.service" and r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert KEY not in errors[0].getMessage()


TEMPLATE_UNCACHED = {
    "text": template_explanation(FACTS, "live"), "source": "template", "ai": False, "cached": False,
}


@pytest.mark.parametrize(
    "retry",
    [
        FakeResponse.error(503, "busy"),
        FakeResponse.error(400, "bad request"),
        FakeResponse.ok(text=GOOD, delay=4.0),  # runs past the live deadline
    ],
    ids=["busy", "4xx", "deadline"],
)
def test_failed_retry_serves_template_never_cached(engine, fake, store, retry) -> None:
    fake.queue(FakeResponse.ok(text=BAD), retry)
    start = time.monotonic()
    resp = _post(engine)
    assert time.monotonic() - start < LIVE_TIMEOUT_S + 0.5
    assert resp.status_code == 200
    assert resp.json() == TEMPLATE_UNCACHED
    assert len(_generates(fake)) == 2
    assert store.writes == 0 and store.rows == {}


def test_engine_down_on_first_attempt_is_still_503(engine, fake, store) -> None:
    fake.queue(FakeResponse.error(503, "busy"), FakeResponse.ok(text=GOOD))
    assert _post(engine).status_code == 503
    assert len(_generates(fake)) == 1


def test_malformed_reply_is_logged_as_malformed(engine, fake, store, caplog) -> None:
    fake.queue(FakeResponse.raw(200, b"not json", content_type="application/json"))
    with caplog.at_level(logging.INFO, logger="api.coach.service"):
        resp = _post(engine)
    assert resp.status_code == 503
    errors = [r.getMessage() for r in caplog.records
              if r.name == "api.coach.service" and r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert "malformed" in errors[0] and "rejected" not in errors[0]


def test_engine_4xx_is_logged_as_rejected(engine, fake, store, caplog) -> None:
    fake.queue(FakeResponse.error(401, "bad key"))
    with caplog.at_level(logging.INFO, logger="api.coach.service"):
        _post(engine)
    errors = [r.getMessage() for r in caplog.records
              if r.name == "api.coach.service" and r.levelno == logging.ERROR]
    assert len(errors) == 1 and "rejected" in errors[0]


# F2: the 0017 text column holds at most 4000 characters.
OVERSIZE = " Raising was the best option here and " + "very " * 900 + "good."


def test_oversize_reply_is_ungrounded_then_retried(engine, fake, store) -> None:
    assert len(OVERSIZE) > service.MAX_TEXT_CHARS
    fake.queue(FakeResponse.ok(text=OVERSIZE), FakeResponse.ok(text=GOOD))
    resp = _post(engine)
    assert resp.json()["source"] == "llm_retry"
    assert resp.json()["text"] == GOOD.strip()


def test_oversize_twice_falls_back_to_stored_template(engine, fake, store) -> None:
    fake.queue(FakeResponse.ok(text=OVERSIZE), FakeResponse.ok(text=OVERSIZE))
    resp = _post(engine)
    assert resp.json()["source"] == "template" and resp.json()["ai"] is False
    assert list(store.rows.values()) == [(template_explanation(FACTS, "live"), "template")]


# --------------------------------------------------------------------------
# 9-10. Time budget
# --------------------------------------------------------------------------


def test_slow_engine_times_out_within_live_budget(engine, fake, store) -> None:
    fake.queue(FakeResponse.ok(text=GOOD, delay=4.0))
    start = time.monotonic()
    resp = _post(engine)
    assert time.monotonic() - start < LIVE_TIMEOUT_S + 0.5
    assert resp.status_code == 503
    assert store.writes == 0


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_read_phase_used_the_budget_so_no_engine_call(engine, fake, store) -> None:
    clock = Clock()
    store.on_read = lambda: setattr(clock, "now", clock.now + LIVE_TIMEOUT_S - 0.4)
    with pytest.raises(service.CoachUnavailable):
        service.explain(uuid.UUID(DECISION), "live", USER, engine, clock=clock)
    assert fake.requests == []
    assert store.writes == 0


class AdvancingEngine(EngineClient):
    """A real client that 'took' ``cost`` seconds of the fake clock per call."""

    def __init__(self, url, key, clock, cost) -> None:
        super().__init__(url, key)
        self.fake_clock, self.cost = clock, cost

    def generate(self, *args, **kwargs):
        result = super().generate(*args, **kwargs)
        self.fake_clock.now += self.cost
        return result


def test_no_time_for_retry_serves_template_uncached(fake, store) -> None:
    clock = Clock()
    slow = AdvancingEngine(fake.url, KEY, clock, LIVE_TIMEOUT_S - 0.4)
    fake.queue(FakeResponse.ok(text=BAD))
    result = service.explain(uuid.UUID(DECISION), "live", USER, slow, clock=clock)
    assert result == Explanation(template_explanation(FACTS, "live"), "template", cached=False)
    assert len(_generates(fake)) == 1
    assert store.writes == 0


def test_generate_gets_the_remaining_budget_as_timeout(fake, store, monkeypatch) -> None:
    clock = Clock()
    seen = []
    engine = EngineClient(fake.url, KEY)
    real = engine.generate

    def spy(*args, **kwargs):
        seen.append(kwargs["timeout"])
        return real(*args, **kwargs)

    monkeypatch.setattr(engine, "generate", spy)
    store.on_read = lambda: setattr(clock, "now", clock.now + 1.0)
    fake.queue(FakeResponse.ok(text=GOOD))
    service.explain(uuid.UUID(DECISION), "live", USER, engine, clock=clock)
    assert seen == [pytest.approx(LIVE_TIMEOUT_S - 1.0 - service.STORE_RESERVE_S)]


# --------------------------------------------------------------------------
# 11-12. Cache
# --------------------------------------------------------------------------


def test_cache_hit_makes_no_engine_call(engine, fake, store) -> None:
    store.seed("Stored text.", "llm_retry")
    resp = _post(engine)
    assert resp.status_code == 200
    assert resp.json() == {"text": "Stored text.", "source": "llm_retry", "ai": True, "cached": True}
    assert fake.requests == []


def test_cache_hit_is_served_while_engine_is_down(engine, fake, store) -> None:
    store.seed("Stored text.", "llm")
    fake.stop()
    resp = _post(engine)
    assert resp.status_code == 200
    assert resp.json()["cached"] is True


def test_template_row_is_served_as_is_without_upgrade(engine, fake, store) -> None:
    store.seed("Template text.", "template")
    resp = _post(engine)
    assert resp.json() == {"text": "Template text.", "source": "template", "ai": False, "cached": True}
    assert fake.requests == []


def test_review_row_does_not_satisfy_live(engine, fake, store) -> None:
    store.seed("Review text.", "llm", mode="review")
    fake.queue(FakeResponse.ok(text=GOOD))
    resp = _post(engine, mode="live")
    assert resp.json()["cached"] is False
    assert len(_generates(fake)) == 1


def test_old_prompt_version_row_is_a_miss(engine, fake, store) -> None:
    store.seed("Old text.", "llm", prompt_version="coach-prompt:v0")
    fake.queue(FakeResponse.ok(text=GOOD))
    assert _post(engine).json()["cached"] is False
    assert len(_generates(fake)) == 1


def test_other_model_row_is_a_miss(engine, fake, store, monkeypatch) -> None:
    store.seed("Other model text.", "llm", model="some-other-model")
    fake.queue(FakeResponse.ok(text=GOOD))
    assert _post(engine).json()["cached"] is False
    assert len(_generates(fake)) == 1


def test_engine_model_reads_env_per_call_and_caps_length(monkeypatch) -> None:
    monkeypatch.delenv("ENGINE_MODEL", raising=False)
    assert engine_model() == DEFAULT_ENGINE_MODEL
    monkeypatch.setenv("ENGINE_MODEL", "  ")
    assert engine_model() == DEFAULT_ENGINE_MODEL
    monkeypatch.setenv("ENGINE_MODEL", " qwen-x ")
    assert engine_model() == "qwen-x"
    monkeypatch.setenv("ENGINE_MODEL", "m" * 300)
    assert engine_model() == "m" * 128


def test_engine_model_change_is_a_cache_miss(engine, fake, store, monkeypatch) -> None:
    store.seed("Default model text.", "llm")
    monkeypatch.setenv("ENGINE_MODEL", "another-model")
    fake.queue(FakeResponse.ok(text=GOOD))
    assert _post(engine).json()["cached"] is False
    assert (DECISION, "live", PROMPT_VERSION, "another-model") in store.rows


# --------------------------------------------------------------------------
# 13. Ungraded decisions
# --------------------------------------------------------------------------


def test_ungraded_gets_template_without_engine_or_store(engine, fake, store) -> None:
    resp = _post(engine, UNGRADED, mode="review")
    assert resp.status_code == 200
    assert resp.json() == {
        "text": template_explanation(FACTS_UNGRADED, "review"),
        "source": "template", "ai": False, "cached": False,
    }
    assert fake.requests == [] and store.writes == 0


def test_ungraded_while_unconfigured_is_still_503(store) -> None:
    resp = _post(EngineClient(None, None), UNGRADED)
    assert resp.status_code == 503
    assert store.reads == 0


# --------------------------------------------------------------------------
# 14-15. Real _read/_store against a scripted connection
# --------------------------------------------------------------------------


class ScriptedCursor:
    def __init__(self, conn) -> None:
        self.conn = conn
        self._result = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=()):
        self.conn.statements.append(sql)
        handler = self.conn.handler
        self._result = handler(sql, params) or []

    def fetchone(self):
        return self._result[0] if self._result else None

    def fetchall(self):
        return list(self._result)


class ScriptedConnection:
    def __init__(self, handler) -> None:
        self.handler = handler
        self.statements: list[str] = []
        self.commits = 0
        self.rollbacks = 0

    def cursor(self):
        return ScriptedCursor(self)

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


@pytest.fixture
def scripted(monkeypatch):
    """Patch the real phases' connection and the owner check with fakes."""
    conns: list[ScriptedConnection] = []
    holder = {"handler": lambda sql, params: []}

    @contextmanager
    def connection(timeout=None):
        holder.setdefault("timeouts", []).append(timeout)
        conn = ScriptedConnection(holder["handler"])
        conns.append(conn)
        yield conn

    def fetch(cur, decision_id, user_id):
        if (str(decision_id), user_id) != (DECISION, USER):
            raise HTTPException(404, "play decision not found")
        return copy.deepcopy(ROW), copy.deepcopy(ACTIONS)

    monkeypatch.setattr(service, "get_connection", connection)
    monkeypatch.setattr(service, "_fetch_decision_review", fetch)
    monkeypatch.delenv("ENGINE_MODEL", raising=False)
    return holder, conns


def _raise_on_coach_table(exc):
    def handler(sql, params):
        if "coach_explanations" in sql:
            raise exc
        return []
    return handler


def test_missing_table_on_lookup_still_generates(engine, fake, scripted) -> None:
    holder, conns = scripted
    holder["handler"] = _raise_on_coach_table(psycopg.errors.UndefinedTable("no table"))
    fake.queue(FakeResponse.ok(text=GOOD))
    resp = _post(engine)
    assert resp.status_code == 200
    assert resp.json() == {"text": GOOD.strip(), "source": "llm", "ai": True, "cached": False}
    assert conns[0].rollbacks == 1
    assert len(conns) == 2 and conns[1].rollbacks == 1  # store also missed the table


def test_missing_table_on_store_returns_uncached(engine, fake, scripted) -> None:
    holder, conns = scripted

    def handler(sql, params):
        if "insert into coach_explanations" in sql:
            raise psycopg.errors.UndefinedTable("no table")
        return []

    holder["handler"] = handler
    fake.queue(FakeResponse.ok(text=GOOD))
    resp = _post(engine)
    assert resp.status_code == 200
    assert resp.json()["cached"] is False
    assert conns[1].rollbacks == 1 and conns[1].commits == 0


def test_other_db_error_on_store_returns_uncached(engine, fake, scripted) -> None:
    holder, conns = scripted

    def handler(sql, params):
        if "insert into coach_explanations" in sql:
            raise psycopg.errors.ForeignKeyViolation("decision vanished")
        return []

    holder["handler"] = handler
    fake.queue(FakeResponse.ok(text=GOOD))
    resp = _post(engine)
    assert resp.status_code == 200
    assert resp.json()["cached"] is False


def test_db_waits_are_bounded_by_the_budget(engine, fake, scripted) -> None:
    holder, _ = scripted
    fake.queue(FakeResponse.ok(text=GOOD))
    assert _post(engine).status_code == 200
    read_timeout, store_timeout = holder["timeouts"]
    assert 0 < read_timeout <= LIVE_TIMEOUT_S
    assert 0 < store_timeout <= LIVE_TIMEOUT_S
    # the read keeps back enough time to still generate and store
    assert read_timeout <= LIVE_TIMEOUT_S - service.MIN_GENERATE_S - service.STORE_RESERVE_S


def test_store_wait_is_what_is_left_after_generation(fake, scripted) -> None:
    holder, _ = scripted
    clock = Clock()
    slow = AdvancingEngine(fake.url, KEY, clock, 2.0)
    fake.queue(FakeResponse.ok(text=GOOD))
    service.explain(uuid.UUID(DECISION), "live", USER, slow, clock=clock)
    read_timeout, store_timeout = holder["timeouts"]
    assert read_timeout == pytest.approx(LIVE_TIMEOUT_S - service.MIN_GENERATE_S - service.STORE_RESERVE_S)
    assert store_timeout == pytest.approx(LIVE_TIMEOUT_S - 2.0)


def test_pool_timeout_on_read_is_503(engine, fake, scripted, monkeypatch) -> None:
    @contextmanager
    def no_conn(timeout=None):
        raise psycopg_pool.PoolTimeout("couldn't get a connection")
        yield  # pragma: no cover

    monkeypatch.setattr(service, "get_connection", no_conn)
    resp = _post(engine)
    assert resp.status_code == 503
    assert resp.json() == {"reason": "coach_unavailable"}
    assert fake.requests == []


def test_get_connection_passes_the_timeout_to_the_pool(monkeypatch) -> None:
    seen = {}

    class Conn:
        autocommit = True

    class Pool:
        @contextmanager
        def connection(self, timeout=None):
            seen["timeout"] = timeout
            yield Conn()

    monkeypatch.setattr(service, "get_pool", lambda: Pool())
    with service.get_connection(1.25) as conn:
        assert conn.autocommit is False
    assert seen["timeout"] == 1.25


def test_no_connection_for_store_returns_uncached(engine, fake, scripted, monkeypatch) -> None:
    holder, conns = scripted
    real = service.get_connection
    calls = []

    @contextmanager
    def flaky(timeout=None):
        calls.append(1)
        if len(calls) == 2:  # the store phase cannot get a connection in time
            raise psycopg_pool.PoolTimeout("couldn't get a connection")
        with real(timeout) as conn:
            yield conn

    monkeypatch.setattr(service, "get_connection", flaky)
    fake.queue(FakeResponse.ok(text=GOOD))
    resp = _post(engine)
    assert resp.status_code == 200
    assert resp.json() == {"text": GOOD.strip(), "source": "llm", "ai": True, "cached": False}


def test_db_error_in_read_phase_propagates(engine, fake, scripted) -> None:
    holder, _ = scripted
    holder["handler"] = _raise_on_coach_table(psycopg.errors.InsufficientPrivilege("nope"))
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        service.explain(uuid.UUID(DECISION), "live", USER, engine)
    assert fake.requests == []


def test_real_read_returns_a_hit_and_commits(engine, scripted) -> None:
    holder, conns = scripted
    seen = {}

    def handler(sql, params):
        if "from coach_explanations" in sql:
            seen["params"] = params
            return [("Stored.", "llm")]
        return []

    holder["handler"] = handler
    facts, hit = service._read(uuid.UUID(DECISION), USER, "review", "m1")
    assert facts == FACTS
    assert hit == Explanation("Stored.", "llm", cached=True)
    assert seen["params"] == (uuid.UUID(DECISION), USER, "review", PROMPT_VERSION, "m1")
    assert conns[0].commits == 1


def test_real_read_404_for_not_owner(engine, scripted) -> None:
    with pytest.raises(HTTPException) as ei:
        service._read(uuid.UUID(DECISION), OTHER, "live", "m1")
    assert ei.value.status_code == 404


def test_store_race_loser_returns_winners_row(scripted) -> None:
    holder, conns = scripted

    def handler(sql, params):
        if "insert into coach_explanations" in sql:
            return []  # on conflict do nothing: no row returned
        if "from coach_explanations" in sql:
            return [("Winner text.", "llm_retry")]
        return []

    holder["handler"] = handler
    result = service._store(FACTS, USER, "live", "m1", "Loser text.", "llm")
    assert result == Explanation("Winner text.", "llm_retry", cached=True)
    assert conns[0].commits == 1


def test_store_winner_returns_its_own_row(scripted) -> None:
    holder, conns = scripted
    seen = {}

    def handler(sql, params):
        if "insert into coach_explanations" in sql:
            seen["params"] = params
            return [("Mine.", "llm")]
        return []

    holder["handler"] = handler
    result = service._store(FACTS, USER, "live", "m1", "Mine.", "llm")
    assert result == Explanation("Mine.", "llm", cached=False)
    assert seen["params"] == (DECISION, USER, "live", PROMPT_VERSION, "m1", "Mine.", "llm")
    assert conns[0].commits == 1


# --------------------------------------------------------------------------
# 16. Logging
# --------------------------------------------------------------------------


def test_one_info_line_without_prompt_text_or_user(engine, fake, store, caplog) -> None:
    fake.queue(FakeResponse.ok(text=BAD), FakeResponse.ok(text=GOOD))
    with caplog.at_level(logging.DEBUG):
        resp = _post(engine)
    assert resp.status_code == 200
    mine = [r for r in caplog.records if r.name == "api.coach.service" and r.levelno == logging.INFO]
    assert len(mine) == 1
    rec = mine[0]
    assert rec.source == "llm_retry" and rec.cached is False and rec.attempts == 2
    assert rec.decision_id == DECISION and rec.mode == "live"
    assert isinstance(rec.elapsed_s, float)
    assert rec.generated_tokens == 3 and rec.finish_reason == "end_of_text"
    for r in caplog.records:
        blob = r.getMessage() + repr(r.__dict__)
        assert SYSTEM_PROMPT not in blob
        assert GOOD.strip() not in blob
        assert USER not in blob
        assert KEY not in blob


def test_cache_hit_logs_one_line(engine, fake, store, caplog) -> None:
    store.seed("Stored text.", "llm")
    with caplog.at_level(logging.INFO, logger="api.coach.service"):
        _post(engine)
    mine = [r for r in caplog.records if r.name == "api.coach.service"]
    assert len(mine) == 1 and mine[0].cached is True and mine[0].attempts == 0


def test_request_id_is_logged(fake, store, caplog, engine) -> None:
    from api.index import app

    app.dependency_overrides[current_user_id] = lambda: USER
    app.dependency_overrides[get_engine_client] = lambda: engine
    try:
        store.seed("Stored text.", "llm")
        with caplog.at_level(logging.INFO, logger="api.coach.service"):
            TestClient(app).post(
                "/api/coach/explain",
                json={"decision_id": DECISION, "mode": "live"},
                headers={"x-request-id": "abcdefgh12-1"},
            )
    finally:
        app.dependency_overrides.clear()
    (rec,) = [r for r in caplog.records if r.name == "api.coach.service"]
    assert rec.rid == "abcdefgh12-1"


def test_coach_logger_has_its_own_json_handler() -> None:
    from api.coach import logs

    logger = logging.getLogger("api.coach")
    mine = [h for h in logger.handlers if getattr(h, logs.MARKER, False)]
    assert len(mine) == 1
    assert logger.getEffectiveLevel() <= logging.INFO
    assert logging.getLogger().handlers == [] or all(
        not getattr(h, logs.MARKER, False) for h in logging.getLogger().handlers
    )  # the root logger (the rest of the app) is left alone


_SUBPROCESS = r"""
import logging, uuid
from api.coach import service
from api.coach.engine import EngineClient
from api.coach.testing import FakeEngine, FakeResponse
from api.test_coach_explain import FACTS, FakeStore, GOOD, BAD, DECISION, USER, KEY

store = FakeStore()
service._read, service._store = store.read, store.store
with FakeEngine(api_key=KEY) as fe:
    engine = EngineClient(fe.url, KEY)
    fe.queue(FakeResponse.ok(text=BAD), FakeResponse.ok(text=GOOD))
    service.explain(uuid.UUID(DECISION), "live", USER, engine)
    fe.queue(FakeResponse.error(503, "busy"))
    store.rows.clear()
    try:
        service.explain(uuid.UUID(DECISION), "live", USER, engine)
    except service.CoachUnavailable:
        pass
logging.getLogger("unrelated").info("must not print")
"""


def test_coach_lines_reach_stderr_as_json_in_a_real_process() -> None:
    """No pytest log capture: a plain interpreter, as uvicorn runs it."""
    env = {k: v for k, v in os.environ.items() if k not in {"ENGINE_MODEL", "DATABASE_URL"}}
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    proc = subprocess.run(
        [sys.executable, "-c", _SUBPROCESS], cwd=root, env=env,
        capture_output=True, text=True, timeout=30,
    )
    assert proc.returncode == 0, proc.stderr
    lines = [json.loads(line) for line in proc.stderr.splitlines() if line.startswith("{")]
    by_msg = {}
    for line in lines:
        by_msg.setdefault(line["msg"], []).append(line)
    (ok,) = by_msg["coach explanation"]
    assert ok["level"] == "INFO" and ok["logger"] == "api.coach.service"
    assert ok["source"] == "llm_retry" and ok["cached"] is False and ok["attempts"] == 2
    assert ok["decision_id"] == DECISION and ok["mode"] == "live"
    (down,) = by_msg["coach unavailable"]
    assert down["level"] == "WARNING" and down["error"] == "EngineUnavailable"
    assert "coach grounding failed" in by_msg  # #56's INFO line shows up too
    assert "must not print" not in proc.stderr + proc.stdout
    for secret in (KEY, USER, GOOD.strip(), SYSTEM_PROMPT):
        assert secret not in proc.stderr + proc.stdout


# --------------------------------------------------------------------------
# 17. Mount
# --------------------------------------------------------------------------


def test_coach_routes_are_mounted_on_the_app() -> None:
    from api.index import app

    # FastAPI nests included routers, so read the mounted paths from OpenAPI.
    paths = app.openapi()["paths"]
    assert "post" in paths["/api/coach/explain"]
    assert "get" in paths["/api/coach/status"]


# ==========================================================================
# DB-backed layer: the real _read/_store against the LOCAL Supabase stack.
# ==========================================================================

COACH_DB_URL = os.environ.get("POTLUCK_COACH_DB_URL")
needs_db = pytest.mark.skipif(not COACH_DB_URL, reason="POTLUCK_COACH_DB_URL not set")
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
PACK = "potluck:m87a:srp-btn-bb:v2"


@pytest.fixture
def db(monkeypatch):
    if urlsplit(COACH_DB_URL).hostname not in LOCAL_HOSTS:
        pytest.fail("refusing a non-local database")

    @contextmanager
    def connection(timeout=None):
        conn = psycopg.connect(COACH_DB_URL)
        conn.autocommit = False
        try:
            yield conn
        finally:
            conn.close()

    with connection() as conn:
        with conn.cursor() as cur:
            cur.execute("select to_regclass('public.coach_explanations')")
            if cur.fetchone()[0] is None:
                pytest.skip("apply 0017 to the local stack first")
            cur.execute("select 1 from play_solve_packs where id = %s", (PACK,))
            if cur.fetchone() is None:
                pytest.skip(f"local stack has no solve pack {PACK}")

    monkeypatch.setattr(service, "get_connection", connection)
    monkeypatch.delenv("ENGINE_MODEL", raising=False)
    users: list[str] = []
    yield connection, users
    with connection() as conn:
        with conn.cursor() as cur:
            for uid in users:
                cur.execute("delete from auth.users where id = %s", (uid,))
        conn.commit()


def _seed_user(connection, users) -> str:
    uid = str(uuid.uuid4())
    with connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "insert into auth.users (id, email, raw_user_meta_data) values (%s, %s, %s)",
                (uid, f"coach58-{uid[:8]}@example.test",
                 psycopg.types.json.Json({"username": f"c58_{uid[:8]}"})),
            )
        conn.commit()
    users.append(uid)
    return uid


def _seed_decision(connection, uid) -> str:
    """One solver-graded flop decision (the ROW/ACTIONS fixture) for ``uid``."""
    with connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                insert into play_sessions
                    (user_id, client_session_id, solve_pack_id, config_snapshot,
                     solution_profile_id, solution_version, table_size, hero_positions,
                     matchup_positions, starting_spot, stack_depth_bb, rake_model, ev_model)
                values (%s, gen_random_uuid(), %s, '{}', 'p', 'v', 2, '{BB}', '{BTN,BB}',
                        'srp', 100, 'none', 'chip')
                returning id
                """,
                (uid, PACK),
            )
            session_id = cur.fetchone()[0]
            cur.execute(
                """
                insert into play_hands
                    (user_id, session_id, client_hand_id, source_hand_id, solve_pack_id,
                     hand_index, hero_position, opponent_positions, spot, stack_depth_bb,
                     starting_street, starting_node_id)
                values (%s, %s, gen_random_uuid(), 'Kd7h2s#0', %s, 0, 'BB', '{BTN}',
                        'srp', 100, 'flop', 'n0')
                returning id
                """,
                (uid, session_id, PACK),
            )
            hand_id = cur.fetchone()[0]
            cur.execute(
                """
                insert into play_decisions
                    (user_id, hand_id, client_decision_id, solve_pack_id, solve_node_id,
                     decision_index, position, spot, stack_depth_bb, street, board_cards,
                     board_texture, hand_class, action_context, chosen_action_code,
                     grading_source, grading_status, grading_version, ev_basis,
                     ev_loss_bb, verdict, alternatives_complete)
                values (%s, %s, gen_random_uuid(), %s, 'n0', 0, 'BB', 'srp', 100, 'flop',
                        %s, %s, %s, %s, 'F', 'solver', 'validated', 'g1',
                        'relative_to_best', 2.0, 'blunder', true)
                returning id
                """,
                (uid, hand_id, PACK, ROW["board_cards"], ROW["board_texture"],
                 ROW["hand_class"], psycopg.types.json.Json(ROW["action_context"])),
            )
            decision_id = cur.fetchone()[0]
            for a in ACTIONS:
                cur.execute(
                    """
                    insert into play_decision_actions
                        (decision_id, user_id, action_code, ordinal, action_label,
                         action_kind, amount_bb, frequency, ev_delta_bb, ev_loss_bb, is_chosen)
                    values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (decision_id, uid, a["action_code"], a["ordinal"], a["action_label"],
                     a["action_kind"], a["amount_bb"], a["frequency"], -a["ev_loss_bb"],
                     a["ev_loss_bb"], a["is_chosen"]),
                )
        conn.commit()
    return str(decision_id)


def _rows(connection, decision_id):
    with connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "select mode, prompt_version, model, text, source from coach_explanations"
                " where decision_id = %s",
                (decision_id,),
            )
            rows = cur.fetchall()
        conn.commit()
    return rows


@needs_db
def test_db_owner_check(db, engine, fake) -> None:
    connection, users = db
    a, b = _seed_user(connection, users), _seed_user(connection, users)
    decision = _seed_decision(connection, a)
    theirs = _post(engine, decision, user=b)
    missing = _post(engine, str(uuid.uuid4()), user=b)
    assert theirs.status_code == missing.status_code == 404
    assert theirs.json() == missing.json()
    assert fake.requests == []


@needs_db
def test_db_store_then_hit(db, engine, fake) -> None:
    connection, users = db
    a = _seed_user(connection, users)
    decision = _seed_decision(connection, a)
    fake.queue(FakeResponse.ok(text=GOOD))
    first = _post(engine, decision, user=a)
    assert first.status_code == 200, first.text
    assert first.json() == {"text": GOOD.strip(), "source": "llm", "ai": True, "cached": False}
    assert _rows(connection, decision) == [
        ("live", PROMPT_VERSION, DEFAULT_ENGINE_MODEL, GOOD.strip(), "llm")
    ]
    second = _post(engine, decision, user=a)
    assert second.json() == {"text": GOOD.strip(), "source": "llm", "ai": True, "cached": True}
    assert len(_generates(fake)) == 1


@needs_db
def test_db_concurrent_requests_store_one_row(db, engine, fake) -> None:
    connection, users = db
    a = _seed_user(connection, users)
    decision = _seed_decision(connection, a)
    fake.latency = 0.3
    fake.queue(FakeResponse.ok(text=GOOD), FakeResponse.ok(text=GOOD_2))
    client = _app(engine, user=a)
    results = []
    barrier = threading.Barrier(2)

    def call():
        barrier.wait()
        results.append(client.post("/api/coach/explain", json={"decision_id": decision, "mode": "live"}))

    threads = [threading.Thread(target=call) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    bodies = [r.json() for r in results]
    assert all(r.status_code == 200 for r in results)
    assert len(_rows(connection, decision)) == 1
    assert bodies[0]["text"] == bodies[1]["text"]
    assert any(b["cached"] for b in bodies)


@needs_db
def test_db_template_row_persists(db, engine, fake) -> None:
    connection, users = db
    a = _seed_user(connection, users)
    decision = _seed_decision(connection, a)
    fake.queue(FakeResponse.ok(text=BAD), FakeResponse.ok(text=BAD))
    first = _post(engine, decision, user=a)
    assert first.json()["source"] == "template"
    assert [r[4] for r in _rows(connection, decision)] == ["template"]
    second = _post(engine, decision, user=a)
    assert second.json()["cached"] is True and second.json()["source"] == "template"
    assert len(_generates(fake)) == 2
