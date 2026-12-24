"""Home-game tracker logic (M15, docs/19).

House style of test_friends.py: the SQL is thin, the decisions are pure
functions tested here. The settlement algorithms live ONLY in this module —
the TypeScript side displays stored transfers and never recomputes them —
so these tests are the whole correctness story for who-pays-whom.
"""
from __future__ import annotations

import pytest

from api.games import (
    ENTRY_KINDS,
    INVITE_ALPHABET,
    SETTLEMENT_MODES,
    banker_transfers,
    can_manage,
    direction_for_kind,
    fewest_transfers,
    ledger_balance,
    new_invite_code,
    player_nets,
    title_case_name,
)


def test_vocabularies_are_pinned():
    assert ENTRY_KINDS == ("buyin", "rebuy", "addon", "cashout")
    assert SETTLEMENT_MODES == ("banker", "fewest_transfers")


def test_invite_codes_avoid_lookalikes_and_are_long_enough():
    for ch in "0O1IL":
        assert ch not in INVITE_ALPHABET
    codes = {new_invite_code() for _ in range(50)}
    assert len(codes) == 50  # no trivial collisions
    for code in codes:
        assert len(code) == 10
        assert all(ch in INVITE_ALPHABET for ch in code)


@pytest.mark.parametrize(
    "role,expected",
    [("owner", True), ("admin", True), ("member", False), (None, False)],
)
def test_can_manage(role, expected):
    assert can_manage(role) is expected


def test_title_case_name_normalises_the_sheet_caps():
    assert title_case_name("VISHNU") == "Vishnu"
    assert title_case_name("MARY JO") == "Mary Jo"
    assert title_case_name("  sahil ") == "Sahil"
    # SAHIL and SAHIR stay distinct — normalisation never merges names.
    assert title_case_name("SAHIL") != title_case_name("SAHIR")


@pytest.mark.parametrize(
    "kind,direction",
    [("buyin", "in"), ("rebuy", "in"), ("addon", "in"), ("cashout", "out")],
)
def test_direction_is_derived_from_kind(kind, direction):
    assert direction_for_kind(kind) == direction


# ---------------------------------------------------------------------
# Ledger math
# ---------------------------------------------------------------------

def test_player_nets_out_minus_in():
    entries = [
        ("a", "in", 6000),
        ("a", "in", 10000),
        ("a", "out", 20000),
        ("b", "in", 6000),
        ("b", "out", 2000),
    ]
    assert player_nets(entries) == {"a": 4000, "b": -4000}


def test_ledger_balance_zero_iff_balanced():
    assert ledger_balance([("a", "in", 6000), ("a", "out", 6000)]) == 0
    # $20 more paid in than out: positive balance, the sign says which way.
    assert ledger_balance([("a", "in", 6000), ("a", "out", 4000)]) == 2000


def _assert_squares(nets: dict[str, int], transfers: list[tuple[str, str, int]]):
    """Replaying the transfers must leave every player exactly at zero."""
    remaining = dict(nets)
    for frm, to, amount in transfers:
        assert amount > 0
        assert frm != to
        remaining[frm] = remaining.get(frm, 0) + amount
        remaining[to] = remaining.get(to, 0) - amount
    assert all(v == 0 for v in remaining.values()), remaining


NETS = {"a": 30000, "b": -20000, "c": -10000, "d": 0}


def test_banker_transfers_all_flow_through_the_banker():
    transfers = banker_transfers(NETS, "c")
    _assert_squares(NETS, transfers)
    assert all("c" in (frm, to) for frm, to, _ in transfers)
    # d is square and gets no transfer; the banker's own net settles
    # implicitly, so at most n-1 transfers.
    assert len(transfers) == 2
    assert ("b", "c", 20000) in transfers
    assert ("c", "a", 30000) in transfers


def test_banker_with_zero_net_banker():
    nets = {"bank": 0, "w": 5000, "l": -5000}
    transfers = banker_transfers(nets, "bank")
    _assert_squares(nets, transfers)
    assert len(transfers) == 2


def test_fewest_transfers_greedy_matches_largest_pair():
    transfers = fewest_transfers(NETS)
    _assert_squares(NETS, transfers)
    assert transfers == [("b", "a", 20000), ("c", "a", 10000)]


def test_fewest_transfers_zero_net_players_are_untouched():
    transfers = fewest_transfers({"x": 0, "y": 0})
    assert transfers == []


def test_fewest_transfers_single_player_and_empty():
    assert fewest_transfers({}) == []
    assert fewest_transfers({"a": 0}) == []


def test_fewest_transfers_deterministic_on_ties():
    nets = {"b": -5000, "a": -5000, "w": 10000}
    # Equal debtors: pid ascending breaks the tie, every run identical.
    assert fewest_transfers(nets) == [("a", "w", 5000), ("b", "w", 5000)]


def test_fewest_transfers_squares_a_messy_table():
    nets = {"a": 12250, "b": -200, "c": -12050, "d": 7300, "e": -7300}
    transfers = fewest_transfers(nets)
    _assert_squares(nets, transfers)
    # Never more transfers than non-zero players minus one.
    assert len(transfers) <= 4


# ---------------------------------------------------------------------
# Ledger authorization (#42): who may enter money for which player.
#
# docs/19's ledger is banker-owned: owners and admins record for anyone
# seated. A plain member may record only for the roster player they have
# claimed — the same player self-entry (api/games_selfentry.py) resolves
# for them. Before #42 any active member could enter any amount for any
# seated player.
# ---------------------------------------------------------------------

GROUP = "00000000-0000-0000-0000-0000000000a1"
SESSION = "00000000-0000-0000-0000-0000000000b1"
ALICE_P = "00000000-0000-0000-0000-0000000000c1"  # claimed by the caller
BOB_P = "00000000-0000-0000-0000-0000000000c2"  # someone else's player
CALLER = "00000000-0000-0000-0000-0000000000d1"


@pytest.mark.parametrize(
    "role,claimed,target,expected",
    [
        ("owner", None, BOB_P, True),
        ("admin", None, BOB_P, True),
        ("owner", ALICE_P, BOB_P, True),
        ("admin", ALICE_P, ALICE_P, True),
        ("member", ALICE_P, ALICE_P, True),
        ("member", ALICE_P, BOB_P, False),
        ("member", None, BOB_P, False),
        ("member", None, ALICE_P, False),
        (None, ALICE_P, ALICE_P, False),
    ],
)
def test_may_enter_for(role, claimed, target, expected):
    from api.games import may_enter_for

    assert may_enter_for(role, claimed, target) is expected


class _FakeCursor:
    """Answers add_entry's queries for one caller in one live session.
    `role` is the caller's group role (None = not a member) and `claimed`
    the roster player they have claimed (None = no claim)."""

    def __init__(self, role, claimed):
        self.role = role
        self.claimed = claimed
        self.inserts: list[tuple] = []
        self._row = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=()):
        import datetime

        q = " ".join(sql.split()).lower()
        if "from game_sessions" in q:
            self._row = (GROUP, "live", "USD")
        elif "from group_members" in q:
            self._row = (self.role,) if self.role else None
        elif "from group_players" in q and "claimed_by_user_id" in q:
            self._row = (self.claimed,) if self.claimed else None
        elif "from session_players" in q:
            self._row = (1,)  # Alice and Bob are both seated
        elif q.startswith("insert into session_entries"):
            self.inserts.append((q, params))
            self._row = (1, datetime.datetime(2026, 12, 1, tzinfo=datetime.timezone.utc))
        else:  # pragma: no cover - a new query needs a scripted answer
            raise AssertionError(f"unscripted query: {q}")

    def fetchone(self):
        return self._row


class _FakeConn:
    def __init__(self, cursor):
        self._cursor = cursor

    def cursor(self):
        return self._cursor

    def commit(self):
        pass

    def rollback(self):
        pass


def _add_entry_as(monkeypatch, role, claimed, target):
    """(status, cursor) for add_entry called by CALLER for `target`."""
    from contextlib import contextmanager

    from fastapi import HTTPException

    import api.games as games_api

    cur = _FakeCursor(role, claimed)

    @contextmanager
    def connection():
        yield _FakeConn(cur)

    monkeypatch.setattr(games_api, "get_connection", connection)
    body = games_api.EntryIn(player_id=target, kind="buyin", amount_cents=6000)
    try:
        games_api.add_entry(SESSION, body, CALLER)
    except HTTPException as exc:
        return exc.status_code, cur
    return 201, cur


def test_plain_member_cannot_enter_for_another_player(monkeypatch):
    status_code, cur = _add_entry_as(monkeypatch, "member", ALICE_P, BOB_P)
    assert status_code == 403
    assert cur.inserts == []


def test_plain_member_without_a_claim_cannot_enter_for_anyone(monkeypatch):
    status_code, cur = _add_entry_as(monkeypatch, "member", None, BOB_P)
    assert status_code == 403
    assert cur.inserts == []


def test_plain_member_can_enter_for_their_own_claimed_player(monkeypatch):
    status_code, cur = _add_entry_as(monkeypatch, "member", ALICE_P, ALICE_P)
    assert status_code == 201
    assert len(cur.inserts) == 1


@pytest.mark.parametrize("role", ["owner", "admin"])
def test_owner_and_admin_can_enter_for_any_seated_player(monkeypatch, role):
    status_code, cur = _add_entry_as(monkeypatch, role, None, BOB_P)
    assert status_code == 201
    assert len(cur.inserts) == 1


def test_non_member_is_still_a_404_not_a_403(monkeypatch):
    status_code, cur = _add_entry_as(monkeypatch, None, ALICE_P, ALICE_P)
    assert status_code == 404
    assert cur.inserts == []


def test_ledger_form_rows_are_stamped_ledger(monkeypatch):
    # Migration 0014's entry_source: 'ledger' for the shared entry form,
    # 'self' for api/games_selfentry.py, NULL for imports and older rows.
    _, cur = _add_entry_as(monkeypatch, "admin", None, BOB_P)
    [(sql, params)] = cur.inserts
    assert "entry_source" in sql
    assert "ledger" in params


# ---------------------------------------------------------------------
# The same rules against a real, fully migrated Postgres, when
# POTLUCK_GAMES_DB_URL points at a throwaway container (never production).
# Bootstrap exactly as api/test_games_tournaments.py describes, applying
# 0001..0016 in order. Without it these skip; the layer above still runs.
# ---------------------------------------------------------------------

import os  # noqa: E402
import uuid  # noqa: E402

GAMES_DB_URL = os.environ.get("POTLUCK_GAMES_DB_URL")
needs_db = pytest.mark.skipif(not GAMES_DB_URL, reason="POTLUCK_GAMES_DB_URL not set")


@pytest.fixture
def db(monkeypatch):
    from contextlib import contextmanager

    import psycopg

    import api.games as games_api

    @contextmanager
    def connection():
        conn = psycopg.connect(GAMES_DB_URL)
        conn.autocommit = False
        try:
            yield conn
        finally:
            conn.close()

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
    """One group: owner, admin, and two plain members — alice (claims
    Alice) and lurker (no claim). A live session seats Alice, Bob (a
    guest) and the owner's Host."""
    owner, admin, alice, lurker = (
        _user(db, n) for n in ("owner", "admin", "alice", "lurker")
    )
    gid = str(_sql(
        db,
        """insert into poker_groups (name, owner_user_id, invite_code)
           values ('G', %s, %s) returning id""",
        (owner, uuid.uuid4().hex[:10].upper()),
    )[0][0])
    for uid, role in ((owner, "owner"), (admin, "admin"), (alice, "member"), (lurker, "member")):
        _sql(
            db,
            "insert into group_members (group_id, user_id, role) values (%s, %s, %s)",
            (gid, uid, role),
        )

    def roster(name, uid):
        return str(_sql(
            db,
            """insert into group_players (group_id, display_name, claimed_by_user_id)
               values (%s, %s, %s) returning id""",
            (gid, name, uid),
        )[0][0])

    host_p, alice_p, bob_p = roster("Host", owner), roster("Alice", alice), roster("Bob", None)
    sid = str(_sql(
        db,
        """insert into game_sessions (group_id, session_date, currency, created_by)
           values (%s, '2026-12-01', 'USD', %s) returning id""",
        (gid, owner),
    )[0][0])
    for pid in (host_p, alice_p, bob_p):
        _sql(db, "insert into session_players (session_id, player_id) values (%s, %s)", (sid, pid))
    yield dict(
        owner=owner, admin=admin, alice=alice, lurker=lurker,
        sid=sid, host_p=host_p, alice_p=alice_p, bob_p=bob_p,
    )
    # The settlement tests (#48) write transfers; other files share this
    # database and count session_settlements globally, so leave none behind.
    _sql(db, "delete from session_settlements where session_id = %s", (sid,))


def _db_status(world, caller, player_id):
    from fastapi import HTTPException

    from api.games import EntryIn, add_entry

    body = EntryIn(player_id=player_id, kind="buyin", amount_cents=6000)
    try:
        add_entry(world["sid"], body, world[caller])
    except HTTPException as exc:
        return exc.status_code
    return 201


def _db_entries(db, sid):
    return _sql(
        db,
        """select player_id::text, created_by::text, entry_source
           from session_entries where session_id = %s order by id""",
        (sid,),
    )


@needs_db
def test_db_plain_member_cannot_enter_for_another_player(db, world):
    assert _db_status(world, "alice", world["bob_p"]) == 403
    assert _db_status(world, "alice", world["host_p"]) == 403
    assert _db_status(world, "lurker", world["bob_p"]) == 403
    assert _db_status(world, "lurker", world["alice_p"]) == 403
    assert _db_entries(db, world["sid"]) == []


@needs_db
def test_db_plain_member_can_enter_for_their_own_claimed_player(db, world):
    assert _db_status(world, "alice", world["alice_p"]) == 201
    assert _db_entries(db, world["sid"]) == [(world["alice_p"], world["alice"], "ledger")]


@needs_db
def test_db_owner_and_admin_can_enter_for_any_seated_player(db, world):
    assert _db_status(world, "admin", world["bob_p"]) == 201
    assert _db_status(world, "owner", world["alice_p"]) == 201
    assert _db_entries(db, world["sid"]) == [
        (world["bob_p"], world["admin"], "ledger"),
        (world["alice_p"], world["owner"], "ledger"),
    ]


@needs_db
def test_db_archived_claim_no_longer_authorizes(db, world):
    _sql(db, "update group_players set archived_at = now() where id = %s", (world["alice_p"],))
    assert _db_status(world, "alice", world["alice_p"]) == 403


# ---------------------------------------------------------------------
# Settlement authorization (#48): who may settle a night, and who may tick
# a transfer paid or unpaid.
#
# Settling writes the night's transfer list and closes the ledger, so it
# belongs to whoever runs the books: owners and admins. Marking a transfer
# paid is a claim about money that changed hands between two people, so it
# belongs to those two people — the payer and the payee, meaning whoever
# has claimed that roster player — plus the managers who keep the books.
# Before #48 any active member could do either. Non-members stay a 404.
# ---------------------------------------------------------------------

CAROL_P = "00000000-0000-0000-0000-0000000000c3"  # a third, unrelated player


@pytest.mark.parametrize(
    "role,expected",
    [("owner", True), ("admin", True), ("member", False), (None, False)],
)
def test_may_settle(role, expected):
    from api.games import may_settle

    assert may_settle(role) is expected


@pytest.mark.parametrize(
    "role,claimed,frm,to,expected",
    [
        # Managers keep the books for every transfer, claim or no claim.
        ("owner", None, ALICE_P, BOB_P, True),
        ("admin", None, ALICE_P, BOB_P, True),
        ("admin", CAROL_P, ALICE_P, BOB_P, True),
        # A plain member is the payer or the payee...
        ("member", ALICE_P, ALICE_P, BOB_P, True),
        ("member", BOB_P, ALICE_P, BOB_P, True),
        # ...in either case of UUID spelling.
        ("member", ALICE_P.upper(), ALICE_P, BOB_P, True),
        # ...or has nothing to do with this transfer.
        ("member", CAROL_P, ALICE_P, BOB_P, False),
        ("member", None, ALICE_P, BOB_P, False),
        (None, ALICE_P, ALICE_P, BOB_P, False),
    ],
)
def test_may_mark_paid(role, claimed, frm, to, expected):
    from api.games import may_mark_paid

    assert may_mark_paid(role, claimed, frm, to) is expected


class _SettleCursor(_FakeCursor):
    """Answers settle_session's and mark_settlement_paid's queries for one
    caller. The live session's ledger is Alice in $60, Bob out $60, so the
    one transfer is Alice → Bob; the stored settlement (id 7) is the same
    transfer."""

    def __init__(self, role, claimed):
        super().__init__(role, claimed)
        self.writes: list[str] = []
        self._rows: list[tuple] = []

    def execute(self, sql, params=()):
        q = " ".join(sql.split()).lower()
        if "from session_entries" in q:
            self._rows = [(ALICE_P, "in", 6000), (BOB_P, "out", 6000)]
        elif "from session_settlements" in q:
            self._row = (SESSION, ALICE_P, BOB_P)
        elif q.startswith(("insert into session_settlements", "update session_settlements", "update game_sessions")):
            self.writes.append(q)
        else:
            super().execute(sql, params)

    def fetchall(self):
        return self._rows


def _call_as(monkeypatch, role, claimed, call):
    """(status, cursor) for `call(games_api)` made by CALLER."""
    from contextlib import contextmanager

    from fastapi import HTTPException

    import api.games as games_api

    cur = _SettleCursor(role, claimed)

    @contextmanager
    def connection():
        yield _FakeConn(cur)

    monkeypatch.setattr(games_api, "get_connection", connection)
    try:
        call(games_api)
    except HTTPException as exc:
        return exc.status_code, cur
    return 200, cur


def _settle(g):
    return g.settle_session(SESSION, g.SettleIn(mode="fewest_transfers"), CALLER)


def _mark(paid):
    return lambda g: g.mark_settlement_paid(7, g.PaidIn(paid=paid), CALLER)


@pytest.mark.parametrize("claimed", [None, ALICE_P])
def test_plain_member_cannot_settle(monkeypatch, claimed):
    # Even a member who is in the night (Alice, the payer) does not settle it.
    status_code, cur = _call_as(monkeypatch, "member", claimed, _settle)
    assert status_code == 403
    assert cur.writes == []


@pytest.mark.parametrize("role", ["owner", "admin"])
def test_owner_and_admin_can_settle(monkeypatch, role):
    status_code, cur = _call_as(monkeypatch, role, None, _settle)
    assert status_code == 200
    assert [w.split(" (")[0].split(" set")[0] for w in cur.writes] == [
        "insert into session_settlements",
        "update game_sessions",
    ]


def test_non_member_settle_is_a_404(monkeypatch):
    status_code, cur = _call_as(monkeypatch, None, None, _settle)
    assert status_code == 404
    assert cur.writes == []


@pytest.mark.parametrize("paid", [True, False])
@pytest.mark.parametrize("claimed", [ALICE_P, BOB_P])
def test_payer_and_payee_can_mark_paid_and_unpaid(monkeypatch, claimed, paid):
    status_code, cur = _call_as(monkeypatch, "member", claimed, _mark(paid))
    assert status_code == 200
    assert len(cur.writes) == 1


@pytest.mark.parametrize("role", ["owner", "admin"])
def test_managers_can_mark_any_transfer_paid(monkeypatch, role):
    status_code, cur = _call_as(monkeypatch, role, CAROL_P, _mark(True))
    assert status_code == 200
    assert len(cur.writes) == 1


@pytest.mark.parametrize("paid", [True, False])
@pytest.mark.parametrize("claimed", [CAROL_P, None])
def test_unrelated_plain_member_cannot_mark_paid(monkeypatch, claimed, paid):
    status_code, cur = _call_as(monkeypatch, "member", claimed, _mark(paid))
    assert status_code == 403
    assert cur.writes == []


def test_non_member_mark_paid_is_a_404(monkeypatch):
    status_code, cur = _call_as(monkeypatch, None, ALICE_P, _mark(True))
    assert status_code == 404
    assert cur.writes == []


# The settlement rules against the real database (#48).

def _db_call(call):
    from fastapi import HTTPException

    try:
        call()
    except HTTPException as exc:
        return exc.status_code
    return 200


def _db_settle(world, caller):
    from api.games import SettleIn, settle_session

    return _db_call(lambda: settle_session(world["sid"], SettleIn(mode="fewest_transfers"), world[caller]))


def _db_balanced_night(db, world):
    """Alice buys in $60 and Bob cashes out $60: one transfer, Alice → Bob."""
    for pid, direction, kind in ((world["alice_p"], "in", "buyin"), (world["bob_p"], "out", "cashout")):
        _sql(
            db,
            """insert into session_entries
                   (session_id, player_id, direction, kind, amount_cents, created_by)
               values (%s, %s, %s, %s, 6000, %s)""",
            (world["sid"], pid, direction, kind, world["owner"]),
        )


def _db_session_status(db, sid):
    return _sql(db, "select status from game_sessions where id = %s", (sid,))[0][0]


@needs_db
def test_db_plain_member_cannot_settle(db, world):
    _db_balanced_night(db, world)
    assert _db_settle(world, "alice") == 403
    assert _db_settle(world, "lurker") == 403
    outsider = _user(db, "outsider")
    world["outsider"] = outsider
    assert _db_settle(world, "outsider") == 404
    assert _db_session_status(db, world["sid"]) == "live"
    assert _sql(db, "select count(*) from session_settlements where session_id = %s", (world["sid"],))[0][0] == 0


@needs_db
@pytest.mark.parametrize("caller", ["owner", "admin"])
def test_db_owner_and_admin_can_settle(db, world, caller):
    _db_balanced_night(db, world)
    assert _db_settle(world, caller) == 200
    assert _db_session_status(db, world["sid"]) == "settled"
    assert _sql(
        db,
        """select from_player_id::text, to_player_id::text, amount_cents
           from session_settlements where session_id = %s""",
        (world["sid"],),
    ) == [(world["alice_p"], world["bob_p"], 6000)]


@needs_db
def test_db_mark_paid_is_for_the_payer_the_payee_and_managers(db, world):
    from api.games import PaidIn, mark_settlement_paid

    _db_balanced_night(db, world)
    assert _db_settle(world, "owner") == 200
    [(settlement_id,)] = _sql(
        db, "select id from session_settlements where session_id = %s", (world["sid"],)
    )

    def mark(caller, paid=True):
        return _db_call(lambda: mark_settlement_paid(settlement_id, PaidIn(paid=paid), world[caller]))

    def paid_at():
        return _sql(db, "select paid_at from session_settlements where id = %s", (settlement_id,))[0][0]

    world["outsider"] = _user(db, "outsider")
    assert mark("outsider") == 404
    # Lurker has claimed nobody: not party to Alice → Bob.
    assert mark("lurker") == 403
    assert paid_at() is None
    # The payer marks it paid, and can take it back.
    assert mark("alice") == 200 and paid_at() is not None
    assert mark("alice", paid=False) == 200 and paid_at() is None
    # Lurker claims Bob, the guest being paid: now they are the payee.
    _sql(db, "update group_players set claimed_by_user_id = %s where id = %s", (world["lurker"], world["bob_p"]))
    assert mark("lurker") == 200 and paid_at() is not None
    # An archived claim no longer makes them the payee.
    _sql(db, "update group_players set archived_at = now() where id = %s", (world["bob_p"],))
    assert mark("lurker", paid=False) == 403 and paid_at() is not None
    # Managers keep the books for every transfer.
    assert mark("admin", paid=False) == 200 and paid_at() is None
    assert mark("owner") == 200 and paid_at() is not None
