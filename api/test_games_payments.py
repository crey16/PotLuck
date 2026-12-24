"""Payment handles for home-game players (M15 extra, issue #11).

House style of test_games.py: the decisions are pure functions tested
directly, and the one write route is exercised against a fake connection
(test_play.py's pattern) so the authorization branches are pinned without a
database. The real-DB RLS check for migration 0011 is run separately against
a throwaway Postgres.

Two properties matter more than any other here:

1. A handle is the DESTINATION of real money. Only the person who claimed
   the roster identity may set it — not the group owner, not an admin —
   because anyone else who could write it could redirect a friend's
   winnings to themselves.
2. A handle is interpolated into a URL. It is validated against a strict
   per-provider charset, server-side, before it is ever stored; the
   database repeats the check as a constraint.
"""
from __future__ import annotations

from uuid import UUID, uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

import api.games_payments as payments_api
from api.games_payments import (
    PAYMENT_PROVIDERS,
    PaymentHandlesIn,
    can_set_handles,
    normalize_handle,
    normalized_handles,
    put_payment_handles,
)

PLAYER = UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa")
GROUP = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
ME = "11111111-1111-4111-8111-111111111111"
OWNER = "22222222-2222-4222-8222-222222222222"


def test_providers_are_pinned():
    # Pinned against lib/games/payments.ts PAYMENT_PROVIDERS and the
    # migration's CHECK; widening one without the others is a bug.
    assert PAYMENT_PROVIDERS == ("venmo", "cashapp", "paypal")


# ---------------------------------------------------------------------
# Handle validation
# ---------------------------------------------------------------------

@pytest.mark.parametrize(
    "provider,raw,expected",
    [
        ("venmo", "Collin-Rey", "Collin-Rey"),
        ("venmo", "@collin_rey", "collin_rey"),  # the sigil people type
        ("venmo", "  abcde  ", "abcde"),
        ("venmo", "a" * 30, "a" * 30),
        ("cashapp", "$CollinR", "CollinR"),
        ("cashapp", "c", "c"),
        ("cashapp", "a1_b2", "a1_b2"),
        ("cashapp", "x" * 20, "x" * 20),
        ("paypal", "CollinRey", "CollinRey"),
        ("paypal", "abc123", "abc123"),
        ("paypal", "p" * 20, "p" * 20),
    ],
)
def test_normalize_accepts_valid_handles(provider, raw, expected):
    assert normalize_handle(provider, raw) == expected


@pytest.mark.parametrize(
    "provider,raw",
    [
        # Venmo: 5-30 of letters, digits, - and _.
        ("venmo", "abcd"),
        ("venmo", "a" * 31),
        ("venmo", "col lin"),
        ("venmo", "collin.rey"),
        ("venmo", "@@collin"),
        ("venmo", "$collin"),
        # Cash App: 1-20 of letters, digits, _, at least one letter.
        ("cashapp", ""),
        ("cashapp", "$"),
        ("cashapp", "12345"),
        ("cashapp", "x" * 21),
        ("cashapp", "col-lin"),
        ("cashapp", "@collin"),
        # PayPal.me: 1-20 letters and digits only.
        ("paypal", "collin_rey"),
        ("paypal", "collin-rey"),
        ("paypal", "p" * 21),
        ("paypal", "paypal.me/collin"),
        # URL-injection shapes, every provider.
        ("venmo", "collin?txn=charge"),
        ("venmo", "collin&amount=999"),
        ("venmo", "collin#frag"),
        ("venmo", "../../evil"),
        ("venmo", "javascript:alert(1)"),
        ("cashapp", "collin/999"),
        ("cashapp", "collin%2F999"),
        ("paypal", "collin/999EUR"),
        ("paypal", "evil.com"),
        ("venmo", "collin\nrey"),
        ("venmo", "cöllin"),  # non-ASCII letters: \w would let these in
        ("paypal", "ｃｏｌｌｉｎ"),  # full-width lookalikes
    ],
)
def test_normalize_rejects_invalid_handles(provider, raw):
    with pytest.raises(ValueError):
        normalize_handle(provider, raw)


def test_normalize_rejects_unknown_provider():
    with pytest.raises(ValueError):
        normalize_handle("zelle", "collin")


def test_normalized_handles_drops_blank_and_keeps_order():
    body = PaymentHandlesIn(venmo="@collin-rey", cashapp="  ", paypal=None)
    assert normalized_handles(body) == {"venmo": "collin-rey"}


def test_normalized_handles_names_the_bad_provider():
    body = PaymentHandlesIn(venmo="collin-rey", paypal="bad_name")
    with pytest.raises(ValueError, match="PayPal"):
        normalized_handles(body)


def test_body_caps_raw_length():
    with pytest.raises(ValidationError):
        PaymentHandlesIn(venmo="a" * 65)


def test_body_rejects_unknown_fields():
    with pytest.raises(ValidationError):
        PaymentHandlesIn(venmo="collin-rey", zelle="x")  # type: ignore[call-arg]


# ---------------------------------------------------------------------
# Who may set a handle
# ---------------------------------------------------------------------

def test_only_the_claimer_can_set_handles():
    assert can_set_handles(ME, ME) is True
    assert can_set_handles(OWNER, ME) is False
    # An unclaimed guest row has no owner of its money: nobody sets it.
    assert can_set_handles(None, ME) is False


# ---------------------------------------------------------------------
# The write route, against a fake connection
# ---------------------------------------------------------------------

class _Cursor:
    def __init__(self, player_row, role):
        self.player_row = player_row
        self.role = role
        self.calls: list[tuple[str, tuple]] = []
        self._one = None
        self.rowcount = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=()):
        normalized = " ".join(sql.split())
        self.calls.append((normalized, params))
        if normalized.startswith("select group_id, claimed_by_user_id from group_players"):
            self._one = self.player_row
        elif normalized.startswith("select role from group_members"):
            self._one = (self.role,) if self.role else None
        elif normalized.startswith("delete from group_player_payment_handles"):
            self._one = None
        elif normalized.startswith("insert into group_player_payment_handles"):
            self._one = None
        else:
            raise AssertionError(f"unexpected SQL: {normalized}")

    def fetchone(self):
        return self._one


class _Conn:
    def __init__(self, cursor):
        self._cursor = cursor
        self.commits = 0
        self.rollbacks = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def cursor(self):
        return self._cursor

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1


def _wire(monkeypatch, player_row, role="member"):
    cursor = _Cursor(player_row, role)
    conn = _Conn(cursor)
    monkeypatch.setattr(payments_api, "get_connection", lambda: conn)
    return cursor, conn


def _writes(cursor):
    return [
        (sql, params)
        for sql, params in cursor.calls
        if sql.startswith(("insert", "delete", "update"))
    ]


def test_claimer_replaces_their_handle_set(monkeypatch):
    cursor, conn = _wire(monkeypatch, (GROUP, ME))
    result = put_payment_handles(
        PLAYER, PaymentHandlesIn(venmo="@collin-rey", paypal="CollinRey"), ME
    )
    assert result == {
        "player_id": str(PLAYER),
        "handles": {"venmo": "collin-rey", "paypal": "CollinRey"},
    }
    assert conn.commits == 1 and conn.rollbacks == 0
    writes = _writes(cursor)
    # Replace semantics: one delete of the whole set, then one insert per
    # handle, all tagged with the claimer's user id.
    assert writes[0][0].startswith("delete from group_player_payment_handles")
    assert writes[0][1] == (str(PLAYER),)
    inserts = [params for sql, params in writes[1:]]
    assert inserts == [
        (str(PLAYER), ME, "venmo", "collin-rey"),
        (str(PLAYER), ME, "paypal", "CollinRey"),
    ]


def test_empty_body_clears_every_handle(monkeypatch):
    cursor, conn = _wire(monkeypatch, (GROUP, ME))
    result = put_payment_handles(PLAYER, PaymentHandlesIn(), ME)
    assert result["handles"] == {}
    writes = _writes(cursor)
    assert len(writes) == 1 and writes[0][0].startswith("delete")
    assert conn.commits == 1


def test_group_owner_cannot_set_a_friends_handle(monkeypatch):
    # The owner is an active member, but ME claimed the row. 403, nothing
    # written: a payment destination belongs to its payee alone.
    cursor, conn = _wire(monkeypatch, (GROUP, ME), role="owner")
    with pytest.raises(HTTPException) as raised:
        put_payment_handles(PLAYER, PaymentHandlesIn(venmo="owner-steals"), OWNER)
    assert raised.value.status_code == 403
    assert _writes(cursor) == []
    assert conn.rollbacks == 1 and conn.commits == 0


def test_unclaimed_guest_row_cannot_carry_handles(monkeypatch):
    cursor, conn = _wire(monkeypatch, (GROUP, None))
    with pytest.raises(HTTPException) as raised:
        put_payment_handles(PLAYER, PaymentHandlesIn(venmo="guest-name"), ME)
    assert raised.value.status_code == 403
    assert _writes(cursor) == []


def test_non_member_gets_404_not_403(monkeypatch):
    # Even if they somehow claimed the row and then left, a non-member must
    # not be able to confirm the player id exists.
    cursor, conn = _wire(monkeypatch, (GROUP, ME), role=None)
    with pytest.raises(HTTPException) as raised:
        put_payment_handles(PLAYER, PaymentHandlesIn(venmo="collin-rey"), ME)
    assert raised.value.status_code == 404
    assert _writes(cursor) == []


def test_missing_or_archived_player_is_404(monkeypatch):
    cursor, conn = _wire(monkeypatch, None)
    with pytest.raises(HTTPException) as raised:
        put_payment_handles(uuid4(), PaymentHandlesIn(venmo="collin-rey"), ME)
    assert raised.value.status_code == 404
    lookup = cursor.calls[0][0]
    assert "archived_at is null" in lookup


def test_invalid_handle_is_422_before_any_sql(monkeypatch):
    cursor, conn = _wire(monkeypatch, (GROUP, ME))
    with pytest.raises(HTTPException) as raised:
        put_payment_handles(
            PLAYER, PaymentHandlesIn(venmo="collin?txn=charge"), ME
        )
    assert raised.value.status_code == 422
    assert cursor.calls == []


def test_route_is_registered_on_the_app():
    # FastAPI 0.141 nests included routers, so app.routes no longer lists
    # them flat; the OpenAPI schema is the stable view of what is served.
    from api.index import app

    paths = app.openapi()["paths"]
    assert "put" in paths["/api/games/players/{player_id}/payment-handles"]


def test_module_never_touches_training_tables():
    import re

    source = open(payments_api.__file__, encoding="utf-8").read().lower()
    # Only the docstring may name them (to say it never touches them).
    code = source.split('"""', 2)[2]
    forbidden = re.compile(r"\b(attempts|skill_stats|play_\w+|xp|streaks?)\b")
    assert forbidden.findall(code) == []
