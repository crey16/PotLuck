"""Player self-entry on a live home-game session (#14, migration 0014).

Two layers, in the house style of test_games.py plus one real-database
layer (the same shape as test_games_disputes.py):

1. The decisions — when a self-entry is allowed, how a repeat buy-in is
   named, what a request body may carry — are pure and tested here with no
   database at all.
2. The route's SQL and authorization run against a real, fully migrated
   Postgres when POTLUCK_SELFENTRY_DB_URL is set (a throwaway container —
   never production). Without it those tests skip.

    docker run --rm -d --name potluck-self-14 -p 55435:5432 \
        -e POSTGRES_PASSWORD=pw postgres:16-alpine
    # bootstrap auth stubs (api/verify_play_lifecycle.py BOOTSTRAP),
    # apply 0001..0008, 0010, 0014, then:
    POTLUCK_SELFENTRY_DB_URL=postgresql://postgres:pw@127.0.0.1:55435/postgres \
        .venv/bin/python -m pytest api/test_games_selfentry.py -q
"""
from __future__ import annotations

import os
import re
import uuid
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from api.games import ENTRY_KINDS, MAX_ENTRY_CENTS
from api.games_selfentry import (
    ENTRY_SOURCES,
    SELF_SOURCE,
    SelfEntryIn,
    decide_self_entry,
    stored_kind,
)

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "supabase/migrations/0014_m15_selfentry.sql"


# ---------------------------------------------------------------------
# Vocabulary — pinned, and identical in the migration and TypeScript
# ---------------------------------------------------------------------

def test_vocabulary_is_pinned():
    assert ENTRY_SOURCES == ("ledger", "self")
    assert SELF_SOURCE == "self"


def test_typescript_mirrors_the_limits_and_sources():
    ts = (ROOT / "lib/games/selfentry.ts").read_text()
    m = re.search(r"export const MAX_ENTRY_CENTS\s*=\s*([\d_]+)", ts)
    assert m and int(m.group(1).replace("_", "")) == MAX_ENTRY_CENTS
    sources = re.search(r"ENTRY_SOURCES\s*=\s*\[([^\]]*)\]", ts)
    assert sources, "ENTRY_SOURCES missing from lib/games/selfentry.ts"
    assert tuple(re.findall(r'"(\w+)"', sources.group(1))) == ENTRY_SOURCES


def test_migration_is_expand_only_and_idempotent():
    sql = MIGRATION.read_text().lower()
    code = "\n".join(
        line.split("--", 1)[0] for line in sql.splitlines()
    )
    assert "add column if not exists entry_source" in code
    for source in ENTRY_SOURCES:
        assert f"'{source}'" in code
    # NULL must stay legal: api/games.py's insert does not write the column
    # (the 0009 ordering hazard — never constrain what old code can't fill).
    assert "entry_source is null or" in code
    assert "not null" not in code
    # RLS stays member-SELECT-only: no policies, no grants, no new tables.
    for forbidden in ("create policy", "grant ", "create table", "0009", "drop "):
        assert forbidden not in code, forbidden


# ---------------------------------------------------------------------
# Request body — the caller never names a player
# ---------------------------------------------------------------------

def test_body_accepts_the_ledger_kinds_and_positive_cents():
    for kind in ENTRY_KINDS:
        assert SelfEntryIn(kind=kind, amount_cents=6000).kind == kind
    assert SelfEntryIn(kind="cashout", amount_cents=1).amount_cents == 1
    assert SelfEntryIn(kind="buyin", amount_cents=MAX_ENTRY_CENTS).amount_cents == MAX_ENTRY_CENTS


def test_body_cannot_name_a_player():
    # The player is resolved from the caller's claim, so naming one —
    # someone else's or even your own — is refused, not ignored.
    with pytest.raises(ValidationError):
        SelfEntryIn(kind="buyin", amount_cents=6000, player_id=str(uuid.uuid4()))


@pytest.mark.parametrize(
    "amount",
    [0, -1, -6000, MAX_ENTRY_CENTS + 1, 60.5, 6000.0, "6000", True, None],
)
def test_bad_amounts_are_refused(amount):
    with pytest.raises(ValidationError):
        SelfEntryIn(kind="buyin", amount_cents=amount)


def test_unknown_kind_is_refused():
    with pytest.raises(ValidationError):
        SelfEntryIn(kind="refund", amount_cents=6000)


# ---------------------------------------------------------------------
# The guard cascade
# ---------------------------------------------------------------------

OK = dict(session_status="live", claimed_player_id="p1", seated=True)


@pytest.mark.parametrize(
    "overrides,expected",
    [
        ({}, None),
        ({"session_status": "settled"}, "session_not_live"),
        ({"session_status": "void"}, "session_not_live"),
        ({"claimed_player_id": None}, "no_claim"),
        ({"claimed_player_id": None, "seated": False}, "no_claim"),
        ({"seated": False}, "not_seated"),
        # A closed night is reported before anything about the caller.
        ({"session_status": "settled", "claimed_player_id": None}, "session_not_live"),
    ],
)
def test_decide_self_entry(overrides, expected):
    assert decide_self_entry(**{**OK, **overrides}) == expected


@pytest.mark.parametrize(
    "kind,has_live_in,expected",
    [
        ("buyin", False, "buyin"),
        ("buyin", True, "rebuy"),  # the first money in is the buy-in
        ("rebuy", False, "rebuy"),
        ("addon", True, "addon"),
        ("cashout", True, "cashout"),
        ("cashout", False, "cashout"),
    ],
)
def test_stored_kind(kind, has_live_in, expected):
    assert stored_kind(kind, has_live_in) == expected


# =====================================================================
# Real database (skipped unless POTLUCK_SELFENTRY_DB_URL is set)
# =====================================================================

DB_URL = os.environ.get("POTLUCK_SELFENTRY_DB_URL")
needs_db = pytest.mark.skipif(not DB_URL, reason="POTLUCK_SELFENTRY_DB_URL not set")


@pytest.fixture
def db(monkeypatch):
    import psycopg

    import api.games as games_api
    import api.games_selfentry as self_api

    @contextmanager
    def connection():
        conn = psycopg.connect(DB_URL)
        conn.autocommit = False
        try:
            yield conn
        finally:
            conn.close()

    monkeypatch.setattr(self_api, "get_connection", connection)
    monkeypatch.setattr(games_api, "get_connection", connection)
    return connection


def _sql(connection, query, params=()):
    with connection() as conn:
        with conn.cursor() as cur:
            cur.execute(query, params)
            rows = cur.fetchall() if cur.description else None
        conn.commit()
    return rows


def _user(connection, label):
    uid = str(uuid.uuid4())
    _sql(
        connection,
        """insert into auth.users (id, email, raw_user_meta_data)
           values (%s, %s, jsonb_build_object('username', %s::text))""",
        (uid, f"{label}-{uid[:8]}@example.test", f"{label}_{uid[:8]}"),
    )
    return uid


@pytest.fixture
def world(db):
    """Group A: owner (claims Host), player (claims Pat, seated), bench
    (claims Bo, NOT seated), lurker (member, no claim), leaver (ex-member
    who still holds a claim, seated). A live session seats Host, Pat,
    Leaver and the guest Gus. An outsider owns group B."""
    owner, player, bench, lurker, leaver, outsider = (
        _user(db, n) for n in ("owner", "player", "bench", "lurker", "leaver", "outsider")
    )
    gid = str(_sql(
        db,
        """insert into poker_groups (name, owner_user_id, invite_code)
           values ('G', %s, %s) returning id""",
        (owner, uuid.uuid4().hex[:10].upper()),
    )[0][0])
    _sql(db, "insert into group_members (group_id, user_id, role) values (%s, %s, 'owner')", (gid, owner))
    for uid in (player, bench, lurker, leaver):
        _sql(db, "insert into group_members (group_id, user_id) values (%s, %s)", (gid, uid))

    def roster(name, uid):
        return str(_sql(
            db,
            """insert into group_players (group_id, display_name, claimed_by_user_id)
               values (%s, %s, %s) returning id""",
            (gid, name, uid),
        )[0][0])

    host_p, pat_p, bo_p, leaver_p, gus_p = (
        roster("Host", owner), roster("Pat", player), roster("Bo", bench),
        roster("Leaver", leaver), roster("Gus", None),
    )

    def session(status="live"):
        sid = str(_sql(
            db,
            """insert into game_sessions (group_id, session_date, currency, created_by)
               values (%s, '2026-12-01', 'USD', %s) returning id""",
            (gid, owner),
        )[0][0])
        for pid in (host_p, pat_p, leaver_p, gus_p):
            _sql(db, "insert into session_players (session_id, player_id) values (%s, %s)", (sid, pid))
        if status != "live":
            _sql(
                db,
                "update game_sessions set status = %s, settled_at = now() where id = %s",
                (status, sid),
            )
        return sid

    sid = session()
    settled = session("settled")
    voided = session("void")
    _sql(
        db,
        "update group_members set left_at = now() where group_id = %s and user_id = %s",
        (gid, leaver),
    )
    return dict(
        owner=owner, player=player, bench=bench, lurker=lurker, leaver=leaver,
        outsider=outsider, gid=gid, sid=sid, settled=settled, voided=voided,
        host_p=host_p, pat_p=pat_p, bo_p=bo_p, gus_p=gus_p,
    )


def _status_of(call):
    try:
        call()
    except HTTPException as exc:
        return exc.status_code
    return 201


def _entries(db, sid):
    return _sql(
        db,
        """select player_id::text, direction, kind, amount_cents,
                  created_by::text, entry_source, voided_at
           from session_entries where session_id = %s order by id""",
        (sid,),
    )


@needs_db
def test_claimed_seated_player_adds_their_own_buyin_and_it_records_who(db, world):
    from api.games_selfentry import add_self_entry

    out = add_self_entry(world["sid"], SelfEntryIn(kind="buyin", amount_cents=6000), world["player"])
    assert out["player_id"] == world["pat_p"]
    assert out["kind"] == "buyin" and out["direction"] == "in"
    [row] = _entries(db, world["sid"])
    assert row == (world["pat_p"], "in", "buyin", 6000, world["player"], "self", None)


@needs_db
def test_repeat_buyin_is_a_rebuy_and_cashout_goes_out(db, world):
    from api.games_selfentry import add_self_entry

    add_self_entry(world["sid"], SelfEntryIn(kind="buyin", amount_cents=6000), world["player"])
    again = add_self_entry(world["sid"], SelfEntryIn(kind="buyin", amount_cents=4000), world["player"])
    out = add_self_entry(world["sid"], SelfEntryIn(kind="cashout", amount_cents=12000), world["player"])
    assert again["kind"] == "rebuy"
    assert out["kind"] == "cashout" and out["direction"] == "out"
    kinds = [(r[1], r[2], r[3]) for r in _entries(db, world["sid"])]
    assert kinds == [("in", "buyin", 6000), ("in", "rebuy", 4000), ("out", "cashout", 12000)]


@needs_db
def test_a_voided_buyin_does_not_make_the_next_one_a_rebuy(db, world):
    from api.games import void_entry
    from api.games_selfentry import add_self_entry

    first = add_self_entry(world["sid"], SelfEntryIn(kind="buyin", amount_cents=6000), world["player"])
    # The player can undo their own self-entry through the existing void flow.
    assert void_entry(first["id"], world["player"])["status"] == "voided"
    again = add_self_entry(world["sid"], SelfEntryIn(kind="buyin", amount_cents=6000), world["player"])
    assert again["kind"] == "buyin"


@needs_db
def test_the_caller_cannot_enter_for_anyone_else(db, world):
    from api.games_selfentry import add_self_entry

    # Whoever calls, the row lands on THEIR claimed player — there is no
    # way to name Gus, Host or anyone else.
    add_self_entry(world["sid"], SelfEntryIn(kind="buyin", amount_cents=2000), world["owner"])
    players = {r[0] for r in _entries(db, world["sid"])}
    assert players == {world["host_p"]}
    assert world["gus_p"] not in players and world["pat_p"] not in players


@needs_db
def test_member_without_a_claim_is_refused(db, world):
    from api.games_selfentry import add_self_entry

    body = SelfEntryIn(kind="buyin", amount_cents=6000)
    assert _status_of(lambda: add_self_entry(world["sid"], body, world["lurker"])) == 403
    assert _entries(db, world["sid"]) == []


@needs_db
def test_archived_claim_counts_as_no_claim(db, world):
    from api.games_selfentry import add_self_entry

    _sql(db, "update group_players set archived_at = now() where id = %s", (world["pat_p"],))
    body = SelfEntryIn(kind="buyin", amount_cents=6000)
    assert _status_of(lambda: add_self_entry(world["sid"], body, world["player"])) == 403


@needs_db
def test_claimed_but_unseated_player_cannot_seat_themselves(db, world):
    from api.games_selfentry import add_self_entry

    body = SelfEntryIn(kind="buyin", amount_cents=6000)
    assert _status_of(lambda: add_self_entry(world["sid"], body, world["bench"])) == 409
    seated = _sql(
        db,
        "select 1 from session_players where session_id = %s and player_id = %s",
        (world["sid"], world["bo_p"]),
    )
    assert seated == []
    assert _entries(db, world["sid"]) == []


@needs_db
def test_non_members_get_404_and_learn_nothing(db, world):
    from api.games_selfentry import add_self_entry

    body = SelfEntryIn(kind="buyin", amount_cents=6000)
    assert _status_of(lambda: add_self_entry(world["sid"], body, world["outsider"])) == 404
    # An ex-member still holding a claim and a seat is a non-member now.
    assert _status_of(lambda: add_self_entry(world["sid"], body, world["leaver"])) == 404
    assert _status_of(lambda: add_self_entry(str(uuid.uuid4()), body, world["player"])) == 404
    assert _entries(db, world["sid"]) == []


@needs_db
def test_settled_and_void_sessions_are_refused(db, world):
    from api.games_selfentry import add_self_entry

    body = SelfEntryIn(kind="cashout", amount_cents=6000)
    assert _status_of(lambda: add_self_entry(world["settled"], body, world["player"])) == 409
    assert _status_of(lambda: add_self_entry(world["voided"], body, world["player"])) == 409
    assert _entries(db, world["settled"]) == [] and _entries(db, world["voided"]) == []


@needs_db
def test_existing_ledger_path_still_writes_without_a_source(db, world):
    """No change to existing /games behaviour: api/games.py's insert does
    not know entry_source exists, and its rows stay NULL."""
    from api.games import EntryIn, add_entry

    add_entry(
        world["sid"],
        EntryIn(player_id=world["gus_p"], kind="buyin", amount_cents=6000),
        world["owner"],
    )
    [row] = _entries(db, world["sid"])
    assert row[0] == world["gus_p"] and row[4] == world["owner"] and row[5] is None


@needs_db
def test_the_manager_can_still_void_a_self_entry(db, world):
    from api.games import void_entry
    from api.games_selfentry import add_self_entry

    out = add_self_entry(world["sid"], SelfEntryIn(kind="buyin", amount_cents=6000), world["player"])
    assert void_entry(out["id"], world["owner"])["status"] == "voided"
    # ...but another plain member cannot void someone else's self-entry.
    out2 = add_self_entry(world["sid"], SelfEntryIn(kind="buyin", amount_cents=6000), world["player"])
    assert _status_of(lambda: void_entry(out2["id"], world["lurker"])) == 403
