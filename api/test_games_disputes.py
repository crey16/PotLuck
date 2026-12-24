"""Disputes on home-game ledger entries (#12, migration 0012).

Two layers, in the house style of test_games.py plus one real-database
layer:

1. The decisions — who may raise, who may resolve, what an "upheld"
   resolution must point at — are pure functions tested here with no
   database at all.
2. The routes' SQL, authorization and append-only guarantees are exercised
   against a real, fully migrated Postgres when POTLUCK_DISPUTES_DB_URL is
   set (a throwaway container — never production). Without it those tests
   skip; the pure layer still runs everywhere.

    docker run --rm -d -p 55433:5432 -e POSTGRES_PASSWORD=pw postgres:16-alpine
    # bootstrap auth stubs, apply 0001..0008, 0010, 0012, then:
    POTLUCK_DISPUTES_DB_URL=postgresql://postgres:pw@127.0.0.1:55433/postgres \
        .venv/bin/python -m pytest api/test_games_disputes.py -q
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

from api.games_disputes import (
    MAX_OPEN_PER_USER_PER_SESSION,
    NOTE_MAX,
    OUTCOMES,
    REASON_MAX,
    REASON_MIN,
    DisputeIn,
    ResolveIn,
    clean_text,
    decide_raise,
    decide_resolve,
)

ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------
# Vocabulary — pinned, and identical on the TypeScript side
# ---------------------------------------------------------------------

def test_vocabularies_are_pinned():
    assert OUTCOMES == ("upheld", "rejected", "withdrawn")
    assert (REASON_MIN, REASON_MAX, NOTE_MAX) == (3, 280, 280)
    assert MAX_OPEN_PER_USER_PER_SESSION == 10


def test_typescript_mirrors_the_python_vocabulary():
    ts = (ROOT / "lib/games/disputes.ts").read_text()
    outcomes = re.search(r"DISPUTE_OUTCOMES\s*=\s*\[([^\]]*)\]", ts)
    assert outcomes, "DISPUTE_OUTCOMES missing from lib/games/disputes.ts"
    assert tuple(re.findall(r'"(\w+)"', outcomes.group(1))) == OUTCOMES
    for name, value in (
        ("REASON_MIN", REASON_MIN),
        ("REASON_MAX", REASON_MAX),
        ("NOTE_MAX", NOTE_MAX),
    ):
        m = re.search(rf"export const {name}\s*=\s*(\d+)", ts)
        assert m and int(m.group(1)) == value, name


def test_migration_check_matches_the_limits():
    sql = (ROOT / "supabase/migrations/0012_m15_disputes.sql").read_text()
    assert f"between {REASON_MIN} and {REASON_MAX}" in sql
    assert f"<= {NOTE_MAX}" in sql


# ---------------------------------------------------------------------
# Text cleaning
# ---------------------------------------------------------------------

def test_clean_text_collapses_whitespace():
    assert clean_text("  cashout   was\n\n$300  ") == "cashout was $300"
    assert clean_text("") == ""


def test_reason_length_is_bounded_after_cleaning():
    assert DisputeIn(reason="  wrong   amount ").reason == "wrong amount"
    with pytest.raises(ValidationError):
        DisputeIn(reason="  a  ")  # 1 char after cleaning
    with pytest.raises(ValidationError):
        DisputeIn(reason="x" * (REASON_MAX + 1))
    assert len(DisputeIn(reason="x" * REASON_MAX).reason) == REASON_MAX


def test_resolve_note_is_optional_and_bounded():
    assert ResolveIn(outcome="rejected").note is None
    assert ResolveIn(outcome="rejected", note="   ").note is None
    assert ResolveIn(outcome="upheld", note=" fixed  it ").note == "fixed it"
    with pytest.raises(ValidationError):
        ResolveIn(outcome="upheld", note="x" * (NOTE_MAX + 1))
    with pytest.raises(ValidationError):
        ResolveIn(outcome="deleted")


# ---------------------------------------------------------------------
# Raising — the guard cascade
# ---------------------------------------------------------------------

RAISE_OK = dict(
    session_status="live",
    entry_voided=False,
    has_open_by_user=False,
    open_by_user_in_session=0,
)


@pytest.mark.parametrize(
    "overrides,expected",
    [
        ({}, None),
        # A settled night is exactly when people notice a wrong number.
        ({"session_status": "settled"}, None),
        ({"session_status": "void"}, "session_void"),
        ({"entry_voided": True}, "entry_voided"),
        ({"has_open_by_user": True}, "duplicate_open"),
        ({"open_by_user_in_session": MAX_OPEN_PER_USER_PER_SESSION}, "too_many_open"),
        ({"open_by_user_in_session": MAX_OPEN_PER_USER_PER_SESSION - 1}, None),
        # Precedence: a void entry is reported before a duplicate.
        ({"entry_voided": True, "has_open_by_user": True}, "entry_voided"),
    ],
)
def test_decide_raise(overrides, expected):
    assert decide_raise(**{**RAISE_OK, **overrides}) == expected


# ---------------------------------------------------------------------
# Resolving — who, and what an upheld dispute must point at
# ---------------------------------------------------------------------

RESOLVE_OK = dict(
    already_resolved=False,
    outcome="rejected",
    role="owner",
    is_raiser=False,
    entry_voided=False,
    replacement=None,
)


@pytest.mark.parametrize(
    "overrides,expected",
    [
        ({}, None),
        ({"role": "admin"}, None),
        ({"role": "member"}, "forbidden"),
        ({"role": "member", "is_raiser": True}, "forbidden"),
        # Only the person who raised it withdraws it — not even the owner.
        ({"outcome": "withdrawn", "is_raiser": True, "role": "member"}, None),
        ({"outcome": "withdrawn", "is_raiser": False, "role": "owner"}, "forbidden"),
        ({"already_resolved": True}, "already_resolved"),
        ({"already_resolved": True, "role": "member"}, "already_resolved"),
        # Upholding means the ledger was corrected through void/re-enter, so
        # the disputed entry must already be voided.
        ({"outcome": "upheld"}, "uphold_needs_void"),
        ({"outcome": "upheld", "entry_voided": True}, None),
        (
            {"outcome": "upheld", "entry_voided": True,
             "replacement": {"same_session": True, "voided": False, "is_disputed_entry": False}},
            None,
        ),
        (
            {"outcome": "upheld", "entry_voided": True,
             "replacement": {"same_session": False, "voided": False, "is_disputed_entry": False}},
            "bad_replacement",
        ),
        (
            {"outcome": "upheld", "entry_voided": True,
             "replacement": {"same_session": True, "voided": True, "is_disputed_entry": False}},
            "bad_replacement",
        ),
        (
            {"outcome": "upheld", "entry_voided": True,
             "replacement": {"same_session": True, "voided": False, "is_disputed_entry": True}},
            "bad_replacement",
        ),
        # A replacement only makes sense on an upheld dispute.
        (
            {"outcome": "rejected",
             "replacement": {"same_session": True, "voided": False, "is_disputed_entry": False}},
            "replacement_not_upheld",
        ),
    ],
)
def test_decide_resolve(overrides, expected):
    assert decide_resolve(**{**RESOLVE_OK, **overrides}) == expected


# =====================================================================
# Real database (skipped unless POTLUCK_DISPUTES_DB_URL is set)
# =====================================================================

DB_URL = os.environ.get("POTLUCK_DISPUTES_DB_URL")
needs_db = pytest.mark.skipif(not DB_URL, reason="POTLUCK_DISPUTES_DB_URL not set")


@pytest.fixture
def db(monkeypatch):
    import psycopg

    import api.games_disputes as disputes_api

    @contextmanager
    def connection():
        conn = psycopg.connect(DB_URL)
        conn.autocommit = False
        try:
            yield conn
        finally:
            conn.close()

    monkeypatch.setattr(disputes_api, "get_connection", connection)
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
    """Two groups. Group A: owner, member, (ex-member), one live session
    with two entries. Group B: its own owner, session and entry."""
    owner, member, outsider, leaver = (
        _user(db, n) for n in ("owner", "member", "outsider", "leaver")
    )

    def group(owner_id, members):
        gid = _sql(
            db,
            """insert into poker_groups (name, owner_user_id, invite_code)
               values ('G', %s, %s) returning id""",
            (owner_id, uuid.uuid4().hex[:10].upper()),
        )[0][0]
        _sql(
            db,
            "insert into group_members (group_id, user_id, role) values (%s, %s, 'owner')",
            (gid, owner_id),
        )
        for uid in members:
            _sql(
                db,
                "insert into group_members (group_id, user_id) values (%s, %s)",
                (gid, uid),
            )
        pid = _sql(
            db,
            """insert into group_players (group_id, display_name, claimed_by_user_id)
               values (%s, 'Host', %s) returning id""",
            (gid, owner_id),
        )[0][0]
        sid = _sql(
            db,
            """insert into game_sessions (group_id, session_date, currency, created_by)
               values (%s, '2026-12-01', 'USD', %s) returning id""",
            (gid, owner_id),
        )[0][0]
        _sql(
            db,
            "insert into session_players (session_id, player_id) values (%s, %s)",
            (sid, pid),
        )
        entries = [
            _sql(
                db,
                """insert into session_entries
                       (session_id, player_id, direction, kind, amount_cents, created_by)
                   values (%s, %s, %s, %s, %s, %s) returning id""",
                (sid, pid, d, k, amt, owner_id),
            )[0][0]
            for d, k, amt in (("in", "buyin", 6000), ("out", "cashout", 6000))
        ]
        return str(gid), str(sid), str(pid), entries

    ga, sa, pa, (ea1, ea2) = group(owner, [member, leaver])
    gb, sb, pb, (eb1, _) = group(outsider, [])
    _sql(
        db,
        "update group_members set left_at = now() where group_id = %s and user_id = %s",
        (ga, leaver),
    )
    return dict(
        owner=owner, member=member, outsider=outsider, leaver=leaver,
        ga=ga, sa=sa, pa=pa, ea1=ea1, ea2=ea2, gb=gb, sb=sb, eb1=eb1,
    )


def _status_of(call):
    try:
        call()
    except HTTPException as exc:
        return exc.status_code
    return 200


@needs_db
def test_member_raises_and_duplicate_open_is_refused(db, world):
    from api.games_disputes import raise_dispute

    out = raise_dispute(world["ea1"], DisputeIn(reason="I bought in for $40"), world["member"])
    assert out["status"] == "open"
    assert _status_of(
        lambda: raise_dispute(world["ea1"], DisputeIn(reason="again"), world["member"])
    ) == 409
    # A different member may raise their own dispute on the same entry.
    assert raise_dispute(world["ea1"], DisputeIn(reason="me too"), world["owner"])["status"] == "open"


@needs_db
def test_non_members_cannot_raise_or_learn_the_entry_exists(db, world):
    from api.games_disputes import raise_dispute

    body = DisputeIn(reason="not my group")
    # Another group's entry is a 404, exactly like a non-existent one.
    assert _status_of(lambda: raise_dispute(world["eb1"], body, world["member"])) == 404
    assert _status_of(lambda: raise_dispute(world["ea1"], body, world["outsider"])) == 404
    assert _status_of(lambda: raise_dispute(world["ea1"], body, world["leaver"])) == 404
    assert _status_of(lambda: raise_dispute(10**12, body, world["member"])) == 404


@needs_db
def test_void_entry_and_void_session_refuse_new_disputes(db, world):
    from api.games_disputes import raise_dispute

    _sql(
        db,
        "update session_entries set voided_at = now(), voided_by = %s where id = %s",
        (world["owner"], world["ea2"]),
    )
    assert _status_of(
        lambda: raise_dispute(world["ea2"], DisputeIn(reason="gone"), world["member"])
    ) == 409
    _sql(db, "update game_sessions set status = 'void' where id = %s", (world["sa"],))
    assert _status_of(
        lambda: raise_dispute(world["ea1"], DisputeIn(reason="void night"), world["member"])
    ) == 409


@needs_db
def test_resolution_authorization(db, world):
    from api.games_disputes import raise_dispute, resolve_dispute

    did = raise_dispute(world["ea1"], DisputeIn(reason="wrong"), world["member"])["id"]
    # A plain member cannot rule on their own dispute; the owner cannot
    # withdraw someone else's; an outsider gets 404 (no existence leak).
    assert _status_of(
        lambda: resolve_dispute(did, ResolveIn(outcome="rejected"), world["member"])
    ) == 403
    assert _status_of(
        lambda: resolve_dispute(did, ResolveIn(outcome="withdrawn"), world["owner"])
    ) == 403
    assert _status_of(
        lambda: resolve_dispute(did, ResolveIn(outcome="rejected"), world["outsider"])
    ) == 404
    assert _status_of(
        lambda: resolve_dispute(did, ResolveIn(outcome="rejected"), world["leaver"])
    ) == 404
    out = resolve_dispute(did, ResolveIn(outcome="rejected", note="counted twice"), world["owner"])
    assert out["status"] == "rejected"


@needs_db
def test_resolution_is_append_only(db, world):
    import psycopg

    from api.games_disputes import raise_dispute, resolve_dispute

    did = raise_dispute(world["ea1"], DisputeIn(reason="wrong"), world["member"])["id"]
    resolve_dispute(did, ResolveIn(outcome="withdrawn"), world["member"])
    # A second ruling is refused — the first one is history.
    assert _status_of(
        lambda: resolve_dispute(did, ResolveIn(outcome="rejected"), world["owner"])
    ) == 409
    # And the schema itself refuses edits, even from the service role.
    for stmt in (
        "update entry_disputes set reason = 'rewritten' where id = %s",
        "update entry_dispute_resolutions set outcome = 'upheld' where dispute_id = %s",
        "delete from entry_dispute_resolutions where dispute_id = %s",
        "delete from entry_disputes where id = %s",
    ):
        with pytest.raises(psycopg.errors.RaiseException):
            _sql(db, stmt, (did,))
    # Withdrawn and resolved, the member may raise a fresh one.
    assert raise_dispute(world["ea1"], DisputeIn(reason="for real"), world["member"])["status"] == "open"


@needs_db
def test_uphold_links_the_void_and_reentry_and_never_touches_the_entry(db, world):
    from api.games_disputes import raise_dispute, resolve_dispute

    before = _sql(
        db,
        "select direction, kind, amount_cents, voided_at from session_entries where id = %s",
        (world["ea1"],),
    )
    did = raise_dispute(world["ea1"], DisputeIn(reason="was $40"), world["member"])["id"]
    after_raise = _sql(
        db,
        "select direction, kind, amount_cents, voided_at from session_entries where id = %s",
        (world["ea1"],),
    )
    assert after_raise == before  # raising changes nothing in the ledger

    # Upholding before the ledger is corrected is refused.
    assert _status_of(
        lambda: resolve_dispute(did, ResolveIn(outcome="upheld"), world["owner"])
    ) == 409
    # The correction happens through the existing flow (void, re-enter)…
    _sql(
        db,
        "update session_entries set voided_at = now(), voided_by = %s where id = %s",
        (world["owner"], world["ea1"]),
    )
    replacement = _sql(
        db,
        """insert into session_entries
               (session_id, player_id, direction, kind, amount_cents, created_by)
           values (%s, %s, 'in', 'buyin', 4000, %s) returning id""",
        (world["sa"], world["pa"], world["owner"]),
    )[0][0]
    # …a replacement from another group's session is refused…
    assert _status_of(
        lambda: resolve_dispute(
            did, ResolveIn(outcome="upheld", replacement_entry_id=world["eb1"]), world["owner"]
        )
    ) == 422
    # …and the ruling links to the corrected entry.
    out = resolve_dispute(
        did, ResolveIn(outcome="upheld", replacement_entry_id=replacement), world["owner"]
    )
    assert out == {"id": did, "status": "upheld"}
    row = _sql(
        db,
        "select outcome, replacement_entry_id, resolved_by::text from entry_dispute_resolutions where dispute_id = %s",
        (did,),
    )
    assert row == [("upheld", replacement, world["owner"])]


@needs_db
def test_rls_members_read_outsiders_see_nothing_nobody_writes(db, world):
    import psycopg

    from api.games_disputes import raise_dispute, resolve_dispute

    did = raise_dispute(world["ea1"], DisputeIn(reason="check this"), world["member"])["id"]
    resolve_dispute(did, ResolveIn(outcome="rejected"), world["owner"])

    def as_user(uid, query, params=()):
        with db() as conn:
            with conn.cursor() as cur:
                cur.execute("set local role authenticated")
                cur.execute("select set_config('request.jwt.claim.sub', %s, true)", (uid,))
                cur.execute(query, params)
                rows = cur.fetchall() if cur.description else None
            conn.rollback()
        return rows

    q_d = "select count(*) from entry_disputes where id = %s"
    q_r = "select count(*) from entry_dispute_resolutions where dispute_id = %s"
    for who, expected in (
        ("member", 1), ("owner", 1), ("outsider", 0), ("leaver", 0),
    ):
        assert as_user(world[who], q_d, (did,)) == [(expected,)], who
        assert as_user(world[who], q_r, (did,)) == [(expected,)], who

    # No write policies: even a member cannot write directly.
    for stmt, params in (
        (
            "insert into entry_disputes (entry_id, session_id, raised_by, reason) values (%s, %s, %s, 'direct')",
            (world["ea2"], world["sa"], world["member"]),
        ),
        (
            "insert into entry_dispute_resolutions (dispute_id, outcome, resolved_by) values (%s, 'upheld', %s)",
            (did, world["owner"]),
        ),
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            as_user(world["member"], stmt, params)


@needs_db
def test_dispute_session_must_match_its_entry(db, world):
    import psycopg

    # Denormalised session_id is checked by the schema, so RLS can never be
    # pointed at the wrong group by a buggy writer.
    with pytest.raises(psycopg.errors.RaiseException):
        _sql(
            db,
            "insert into entry_disputes (entry_id, session_id, raised_by, reason) values (%s, %s, %s, 'mismatch')",
            (world["ea1"], world["sb"], world["member"]),
        )


@needs_db
def test_deleting_a_session_still_cascades_through_disputes(db, world):
    from api.games_disputes import raise_dispute, resolve_dispute

    did = raise_dispute(world["ea1"], DisputeIn(reason="cleanup"), world["member"])["id"]
    resolve_dispute(did, ResolveIn(outcome="withdrawn"), world["member"])
    # docs/20's manual group cleanup deletes game_sessions first; the
    # append-only guard must not block that cascade.
    _sql(db, "delete from game_sessions where id = %s", (world["sa"],))
    assert _sql(db, "select count(*) from entry_disputes where id = %s", (did,)) == [(0,)]
