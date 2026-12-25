"""Home game tournaments (#13, migration 0013).

Two layers, in the house style of test_games.py plus one real-database
layer:

1. The money — prize pool, percent → cents, the remainder rule, structure
   validation, and the results leaderboard — is pure functions tested here
   with no database at all. These tests are the whole correctness story for
   tournament payouts: the TypeScript side only formats what the API says.
2. The routes' SQL, authorization, RLS and separation from cash are
   exercised against a real, fully migrated Postgres when
   POTLUCK_TOURNAMENTS_DB_URL is set (a throwaway container — never
   production). Without it those tests skip; the pure layer still runs.

    docker run --rm -d --name potluck-tourn-13 -p 55434:5432 \
        -e POSTGRES_PASSWORD=pw postgres:16-alpine
    # bootstrap auth stubs, apply 0001..0008, 0010, 0013, then:
    POTLUCK_TOURNAMENTS_DB_URL=postgresql://postgres:pw@127.0.0.1:55434/postgres \
        .venv/bin/python -m pytest api/test_games_tournaments.py -q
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

from api.games_tournaments import (
    MAX_ADDONS,
    MAX_BUYIN_CENTS,
    MAX_ENTRANTS,
    MAX_REENTRIES,
    PAYOUT_MODES,
    EntrantCost,
    PayoutError,
    PayoutStructureIn,
    entrant_paid_in_cents,
    prize_pool_cents,
    resolve_payouts,
    tournament_leaderboard,
    validate_places,
)

ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------
# Vocabulary and limits — pinned, and identical in SQL and TypeScript
# ---------------------------------------------------------------------

def test_vocabulary_and_limits_are_pinned():
    assert PAYOUT_MODES == ("percent", "amount")
    assert (MAX_BUYIN_CENTS, MAX_REENTRIES, MAX_ADDONS, MAX_ENTRANTS) == (
        1_000_000, 20, 5, 60,
    )
    # The worst-case pool still fits a Postgres integer column.
    worst = MAX_ENTRANTS * (MAX_BUYIN_CENTS * (1 + MAX_REENTRIES) + MAX_BUYIN_CENTS * MAX_ADDONS)
    assert worst < 2**31 - 1


def test_migration_checks_match_the_limits():
    sql = (ROOT / "supabase/migrations/0013_m15_tournaments.sql").read_text()
    assert f"between 1 and {MAX_BUYIN_CENTS}" in sql
    assert f"reentries between 0 and {MAX_REENTRIES}" in sql
    assert f"addons between 0 and {MAX_ADDONS}" in sql
    assert f"between 1 and {MAX_ENTRANTS}" in sql


def test_typescript_mirrors_the_python_limits():
    ts = (ROOT / "lib/games/tournaments.ts").read_text()
    modes = re.search(r"PAYOUT_MODES\s*=\s*\[([^\]]*)\]", ts)
    assert modes, "PAYOUT_MODES missing from lib/games/tournaments.ts"
    assert tuple(re.findall(r'"(\w+)"', modes.group(1))) == PAYOUT_MODES
    for name, value in (
        ("MAX_BUYIN_CENTS", MAX_BUYIN_CENTS),
        ("MAX_REENTRIES", MAX_REENTRIES),
        ("MAX_ADDONS", MAX_ADDONS),
        ("MAX_ENTRANTS", MAX_ENTRANTS),
    ):
        m = re.search(rf"export const {name}\s*=\s*([\d_]+)", ts)
        assert m and int(m.group(1).replace("_", "")) == value, name


def test_typescript_does_no_payout_math():
    """Percent → cents and the remainder rule exist once, here. The client
    may parse what the owner typed into basis points and format the cents
    the API returns; it must never turn a share into money."""
    sources = [ROOT / "lib/games/tournaments.ts"]
    sources += sorted((ROOT / "components/games/tournaments").glob("*.tsx"))
    assert len(sources) > 1, "tournament components missing"
    for path in sources:
        src = path.read_text()
        assert not re.search(r"pool\w*\s*\*|\*\s*\w*pool", src, re.I), path
        assert not re.search(r"Math\.(floor|round|trunc)", src), path


def test_tournament_schema_never_touches_cash_or_training_tables():
    """No foreign key, query or write from tournaments into the cash ledger
    or any training table. Comments and docstrings may name them; code may
    not."""
    import ast

    sql = (ROOT / "supabase/migrations/0013_m15_tournaments.sql").read_text()
    sql_code = "\n".join(l.split("--")[0] for l in sql.splitlines())
    src = (ROOT / "api/games_tournaments.py").read_text()
    tree = ast.parse(src)
    doc = ast.get_docstring(tree, clean=False) or ""
    py_code = "\n".join(l.split("#")[0] for l in src.replace(doc, "").splitlines())
    py_strings = "\n".join(
        n.value for n in ast.walk(tree)
        if isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value != doc
    )
    forbidden = r"\b(game_sessions|session_entries|session_settlements|session_players|attempts|skill_stats|play_\w+|xp\w*|streak\w*)\b"
    assert not re.search(forbidden, sql_code), re.search(forbidden, sql_code)
    # SQL inside the Python module lives in string constants.
    sql_in_py = "\n".join(
        s for s in py_strings.split("\n") if re.search(r"\b(select|insert|update|delete|from|join)\b", s)
    )
    assert not re.search(forbidden, sql_in_py), re.search(forbidden, sql_in_py)
    assert "import api.play" not in py_code and "from api.progress" not in py_code


# ---------------------------------------------------------------------
# The prize pool
# ---------------------------------------------------------------------

def test_paid_in_counts_reentries_at_the_buyin_and_addons_at_their_price():
    assert entrant_paid_in_cents(2000, None, reentries=0, addons=0) == 2000
    assert entrant_paid_in_cents(2000, None, reentries=2, addons=0) == 6000
    assert entrant_paid_in_cents(2000, 1000, reentries=1, addons=1) == 5000


def test_addons_without_an_addon_price_are_refused():
    with pytest.raises(PayoutError) as exc:
        entrant_paid_in_cents(2000, None, reentries=0, addons=1)
    assert exc.value.code == "no_addon"


def test_prize_pool_is_the_sum_of_everything_paid_in():
    entrants = [
        EntrantCost("a", reentries=0, addons=1),
        EntrantCost("b", reentries=2, addons=0),
        EntrantCost("c", reentries=0, addons=0),
    ]
    # a: 20+10, b: 3×20, c: 20 → $110
    assert prize_pool_cents(2000, 1000, entrants) == 11000
    assert prize_pool_cents(2000, 1000, []) == 0


# ---------------------------------------------------------------------
# Payouts — percent → cents and the remainder rule
# ---------------------------------------------------------------------

def test_percent_structure_resolves_exactly_when_it_divides():
    assert resolve_payouts(10000, "percent", [5000, 3000, 2000]) == [5000, 3000, 2000]


def test_leftover_cents_go_to_the_top_places_one_each():
    # $100.00 three ways at 33.34/33.33/33.33 → exact, no rest.
    assert resolve_payouts(10000, "percent", [3334, 3333, 3333]) == [3334, 3333, 3333]
    # $1.00 at 50/30/20 of 101 cents: floors 50, 30, 20 = 100 → 1 cent to 1st.
    assert resolve_payouts(101, "percent", [5000, 3000, 2000]) == [51, 30, 20]
    # 7 cents, three equal-ish shares: floors 2,2,2 → 1 left → 1st.
    assert resolve_payouts(7, "percent", [3334, 3333, 3333]) == [3, 2, 2]
    # 11 cents at 40/30/30: floors 4, 3, 3 → 1 left → 1st.
    assert resolve_payouts(11, "percent", [4000, 3000, 3000]) == [5, 3, 3]
    # Two cents left go to 1st and 2nd, never two to 1st.
    assert resolve_payouts(5, "percent", [3334, 3333, 3333]) == [2, 2, 1]


def test_remainder_rule_is_exact_on_a_real_pool():
    # 13 entrants × $35 + 4 re-entries = $595.00, paid 50/30/20.
    pool = 59500
    out = resolve_payouts(pool, "percent", [5000, 3000, 2000])
    assert out == [29750, 17850, 11900]
    assert sum(out) == pool
    # An awkward pool: $123.47 at 65/35.
    out = resolve_payouts(12347, "percent", [6500, 3500])
    assert sum(out) == 12347
    assert out == [8026, 4321]  # floors 8025, 4321 → 1 cent to 1st


@pytest.mark.parametrize("pool", [1, 2, 3, 99, 100, 101, 997, 12347, 59500, 1_234_567])
@pytest.mark.parametrize(
    "shares",
    [[10000], [6500, 3500], [5000, 3000, 2000], [4000, 2500, 1500, 1200, 800], [3334, 3333, 3333]],
)
def test_percent_payouts_always_sum_to_the_pool_and_never_increase(pool, shares):
    try:
        out = resolve_payouts(pool, "percent", shares)
    except PayoutError as exc:
        # A pool too small to give every paid place a cent is refused, never
        # paid as a $0.00 "prize"; a real pool never gets near this.
        assert exc.code == "zero_payout"
        assert pool < 100 * len(shares)
        return
    assert sum(out) == pool
    assert all(v > 0 for v in out)
    assert out == sorted(out, reverse=True)
    # Each place is within one cent of its exact share.
    for value, bp in zip(out, shares):
        assert abs(value - pool * bp / 10000) < 1


def test_amount_structure_must_equal_the_pool_exactly():
    assert resolve_payouts(11000, "amount", [6000, 3000, 2000]) == [6000, 3000, 2000]
    with pytest.raises(PayoutError) as exc:
        resolve_payouts(11000, "amount", [6000, 3000, 1999])
    assert exc.value.code == "payout_mismatch"
    assert exc.value.detail == {
        "error": "payout_mismatch",
        "pool_cents": 11000,
        "payout_total_cents": 10999,
    }
    with pytest.raises(PayoutError) as exc:
        resolve_payouts(11000, "amount", [6000, 3000, 2001])
    assert exc.value.code == "payout_mismatch"


def test_a_chop_is_a_fixed_amount_structure_with_equal_amounts():
    # Ties are not shared places; a heads-up chop is recorded as amounts.
    assert resolve_payouts(10000, "amount", [5000, 5000]) == [5000, 5000]


@pytest.mark.parametrize(
    "mode,values,code",
    [
        ("percent", [5000, 3000], "percent_total"),         # 80%
        ("percent", [6000, 3000, 2000], "percent_total"),   # 110%
        ("percent", [3000, 5000, 2000], "increasing"),      # 2nd pays more than 1st
        ("amount", [2000, 9000], "increasing"),
        ("percent", [10000, 0], "non_positive"),
        ("amount", [11000, -1000], "non_positive"),
        ("percent", [], "empty"),
        ("amount", [], "empty"),
    ],
)
def test_invalid_structures_are_refused(mode, values, code):
    with pytest.raises(PayoutError) as exc:
        resolve_payouts(10000, mode, values)
    assert exc.value.code == code


def test_an_empty_pool_pays_nothing():
    with pytest.raises(PayoutError) as exc:
        resolve_payouts(0, "percent", [10000])
    assert exc.value.code == "empty_pool"


def test_structure_body_is_bounded():
    assert PayoutStructureIn(mode="percent", values=[5000, 5000]).values == [5000, 5000]
    with pytest.raises(ValidationError):
        PayoutStructureIn(mode="split", values=[10000])
    with pytest.raises(ValidationError):
        PayoutStructureIn(mode="amount", values=[1] * (MAX_ENTRANTS + 1))


# ---------------------------------------------------------------------
# Places — ties refused explicitly
# ---------------------------------------------------------------------

def test_places_must_cover_every_paid_place_without_ties():
    entrants = {"a", "b", "c", "d"}
    assert validate_places({"a": 1, "b": 2, "c": 3}, entrants, paid_places=3) is None
    assert validate_places({"a": 1, "b": 2}, entrants, paid_places=2) is None
    # Recording unpaid places too is fine.
    assert validate_places({"a": 1, "b": 2, "c": 3, "d": 4}, entrants, paid_places=2) is None


@pytest.mark.parametrize(
    "places,paid,code",
    [
        ({"a": 1, "b": 1}, 1, "tie"),                     # two players, one place
        ({"a": 1}, 2, "unfilled_place"),                  # 2nd is paid but nobody finished 2nd
        ({"a": 1, "b": 3}, 2, "unfilled_place"),
        ({"a": 1, "z": 2}, 2, "not_entrant"),
        ({"a": 0}, 1, "bad_place"),
        ({"a": 1, "b": 5}, 1, "bad_place"),               # 5th of 4 entrants
        ({"a": 1, "b": 2, "c": 3, "d": 4}, 5, "too_many_paid"),
    ],
)
def test_bad_places_are_refused(places, paid, code):
    assert validate_places(places, {"a", "b", "c", "d"}, paid_places=paid) == code


# ---------------------------------------------------------------------
# The results leaderboard — tournament rows only, recomputed
# ---------------------------------------------------------------------

def _night(tid, buyin, addon, entrants, payouts):
    return {
        "id": tid,
        "buyin_cents": buyin,
        "addon_cents": addon,
        "entrants": [
            {"player_id": p, "reentries": r, "addons": a, "finish_place": f}
            for p, r, a, f in entrants
        ],
        "payouts": [{"player_id": p, "place": pl, "amount_cents": amt} for p, pl, amt in payouts],
    }


def test_leaderboard_counts_itm_wins_finishes_and_profit():
    nights = [
        # $20, 4 runners, b re-entered once: pool $100 → 70/30.
        _night("t1", 2000, None,
               [("a", 0, 0, 1), ("b", 1, 0, 2), ("c", 0, 0, 3), ("d", 0, 0, None)],
               [("a", 1, 7000), ("b", 2, 3000)]),
        # $10 + $10 add-on, 3 runners all add on: pool $60 → winner takes all.
        _night("t2", 1000, 1000,
               [("a", 0, 1, 3), ("b", 0, 1, 1), ("c", 0, 1, 2)],
               [("b", 1, 6000)]),
    ]
    rows = {r["player_id"]: r for r in tournament_leaderboard(nights)}
    assert rows["a"] == {
        "player_id": "a", "tournaments": 2, "itm": 1, "wins": 1, "best_finish": 1,
        "paid_in_cents": 4000, "won_cents": 7000, "profit_cents": 3000,
    }
    assert rows["b"]["paid_in_cents"] == 4000 + 2000
    assert rows["b"]["won_cents"] == 9000
    assert rows["b"]["profit_cents"] == 3000
    assert (rows["b"]["itm"], rows["b"]["wins"]) == (2, 1)
    assert rows["c"]["profit_cents"] == -4000
    assert rows["c"]["best_finish"] == 2
    assert rows["d"]["best_finish"] is None
    assert rows["d"]["itm"] == 0
    # Payouts equal the pool, so tournament profit is zero-sum.
    assert sum(r["profit_cents"] for r in rows.values()) == 0
    # Sorted by profit, then ITM, then wins, then player id.
    order = [r["player_id"] for r in tournament_leaderboard(nights)]
    assert order == ["b", "a", "d", "c"]


def test_leaderboard_is_empty_without_finished_nights():
    assert tournament_leaderboard([]) == []


def test_leaderboard_takes_no_cash_input():
    """The only input is tournament nights; there is no parameter through
    which a cash session could be mixed in."""
    import inspect

    params = list(inspect.signature(tournament_leaderboard).parameters)
    assert params == ["tournaments"]


# =====================================================================
# Real database (skipped unless POTLUCK_TOURNAMENTS_DB_URL is set)
# =====================================================================

DB_URL = os.environ.get("POTLUCK_TOURNAMENTS_DB_URL")
needs_db = pytest.mark.skipif(not DB_URL, reason="POTLUCK_TOURNAMENTS_DB_URL not set")


@pytest.fixture
def db(monkeypatch):
    import psycopg

    import api.games_tournaments as tournaments_api

    @contextmanager
    def connection():
        conn = psycopg.connect(DB_URL)
        conn.autocommit = False
        try:
            yield conn
        finally:
            conn.close()

    monkeypatch.setattr(tournaments_api, "get_connection", connection)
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
    """Group A: owner, admin, member, ex-member, four roster players and a
    settled cash night. Group B: an outsider's own group and player."""
    owner, admin, member, outsider, leaver = (
        _user(db, n) for n in ("owner", "admin", "member", "outsider", "leaver")
    )

    def group(owner_id):
        gid = str(_sql(
            db,
            """insert into poker_groups (name, owner_user_id, invite_code)
               values ('G', %s, %s) returning id""",
            (owner_id, uuid.uuid4().hex[:10].upper()),
        )[0][0])
        _sql(db, "insert into group_members (group_id, user_id, role) values (%s, %s, 'owner')",
             (gid, owner_id))
        return gid

    ga = group(owner)
    for uid, role in ((admin, "admin"), (member, "member"), (leaver, "member")):
        _sql(db, "insert into group_members (group_id, user_id, role) values (%s, %s, %s)",
             (ga, uid, role))
    _sql(db, "update group_members set left_at = now() where group_id = %s and user_id = %s",
         (ga, leaver))
    players = [
        str(_sql(db, "insert into group_players (group_id, display_name) values (%s, %s) returning id",
                 (ga, name))[0][0])
        for name in ("Ann", "Ben", "Cat", "Dan")
    ]
    gb = group(outsider)
    pb = str(_sql(db, "insert into group_players (group_id, display_name) values (%s, 'Zed') returning id",
                  (gb,))[0][0])

    # A settled cash night in group A: Ann +$50, Ben −$50.
    sid = _sql(
        db,
        """insert into game_sessions (group_id, session_date, currency, created_by, status, settled_at)
           values (%s, '2026-12-01', 'USD', %s, 'settled', now()) returning id""",
        (ga, owner),
    )[0][0]
    for pid in players[:2]:
        _sql(db, "insert into session_players (session_id, player_id) values (%s, %s)", (sid, pid))
    for pid, d, k, amt in (
        (players[0], "in", "buyin", 5000), (players[1], "in", "buyin", 5000),
        (players[0], "out", "cashout", 10000),
    ):
        _sql(db, """insert into session_entries
                        (session_id, player_id, direction, kind, amount_cents, created_by)
                    values (%s, %s, %s, %s, %s, %s)""",
             (sid, pid, d, k, amt, owner))
    return dict(owner=owner, admin=admin, member=member, outsider=outsider, leaver=leaver,
                ga=ga, gb=gb, players=players, pb=pb, sid=str(sid))


def _status_of(call):
    try:
        call()
    except HTTPException as exc:
        return exc.status_code
    return 200


def _create(world, who="member", **over):
    from api.games_tournaments import TournamentCreateIn, create_tournament

    body = dict(tournament_date="2026-12-05", buyin_cents=2000, addon_cents=1000,
                player_ids=world["players"], name="Friday freezeout")
    body.update(over)
    return create_tournament(world["ga"], TournamentCreateIn(**body), world[who])["id"]


def _finish_body(world, mode="percent", values=(7000, 3000)):
    from api.games_tournaments import FinishIn

    p = world["players"]
    return FinishIn(mode=mode, values=list(values),
                    places=[{"player_id": p[0], "place": 1}, {"player_id": p[1], "place": 2},
                            {"player_id": p[2], "place": 3}])


@needs_db
def test_member_creates_and_records_rebuys_and_addons(db, world):
    from api.games_tournaments import CountsIn, set_entrant_counts, tournament_summary

    tid = _create(world)
    p = world["players"]
    set_entrant_counts(tid, p[1], CountsIn(reentries=1, addons=1), world["member"])
    set_entrant_counts(tid, p[0], CountsIn(reentries=0, addons=1), world["member"])
    summary = tournament_summary(tid, world["member"])
    # 4×$20 + 1 re-entry $20 + 2 add-ons $10 = $120.
    assert summary["prize_pool_cents"] == 12000
    by = {e["player_id"]: e for e in summary["entrants"]}
    assert by[p[1]]["entries"] == 2
    assert by[p[1]]["paid_in_cents"] == 5000


@needs_db
def test_non_members_get_404_everywhere(db, world):
    from api.games_tournaments import (
        CountsIn, EntrantIn, PayoutStructureIn, TournamentCreateIn, add_entrant,
        create_tournament, finish_tournament, group_tournament_leaderboard,
        payout_preview, set_entrant_counts, tournament_summary,
    )

    tid = _create(world)
    p = world["players"]
    body = TournamentCreateIn(tournament_date="2026-12-05", buyin_cents=2000, player_ids=p)
    for who in ("outsider", "leaver"):
        uid = world[who]
        assert _status_of(lambda: create_tournament(world["ga"], body, uid)) == 404
        assert _status_of(lambda: tournament_summary(tid, uid)) == 404
        assert _status_of(lambda: add_entrant(tid, EntrantIn(player_id=p[0]), uid)) == 404
        assert _status_of(lambda: set_entrant_counts(tid, p[0], CountsIn(reentries=1, addons=0), uid)) == 404
        assert _status_of(lambda: payout_preview(tid, PayoutStructureIn(mode="percent", values=[10000]), uid)) == 404
        assert _status_of(lambda: finish_tournament(tid, _finish_body(world), uid)) == 404
        assert _status_of(lambda: group_tournament_leaderboard(world["ga"], uid)) == 404
    assert _status_of(lambda: tournament_summary(str(uuid.uuid4()), world["member"])) == 404


@needs_db
def test_roster_players_from_another_group_are_refused(db, world):
    from api.games_tournaments import EntrantIn, add_entrant

    assert _status_of(lambda: _create(world, player_ids=[world["pb"]])) == 422
    tid = _create(world)
    assert _status_of(lambda: add_entrant(tid, EntrantIn(player_id=world["pb"]), world["member"])) == 404


@needs_db
def test_only_managers_finish_reopen_void_and_remove(db, world):
    from api.games_tournaments import (
        finish_tournament, remove_entrant, reopen_tournament, void_tournament,
    )

    tid = _create(world)
    p = world["players"]
    assert _status_of(lambda: finish_tournament(tid, _finish_body(world), world["member"])) == 403
    assert _status_of(lambda: remove_entrant(tid, p[3], world["member"])) == 403
    assert _status_of(lambda: void_tournament(tid, world["member"])) == 403

    out = finish_tournament(tid, _finish_body(world), world["admin"])
    # $80 pool at 70/30.
    assert out["prize_pool_cents"] == 8000
    assert [(x["place"], x["amount_cents"]) for x in out["payouts"]] == [(1, 5600), (2, 2400)]
    assert _status_of(lambda: reopen_tournament(tid, world["member"])) == 403
    assert reopen_tournament(tid, world["owner"])["status"] == "open"
    assert _sql(db, "select count(*) from tournament_payouts where tournament_id = %s", (tid,)) == [(0,)]
    assert void_tournament(tid, world["owner"])["status"] == "void"


@needs_db
def test_finish_refuses_mismatched_amounts_and_ties(db, world):
    from api.games_tournaments import FinishIn, finish_tournament

    tid = _create(world)
    p = world["players"]
    with pytest.raises(HTTPException) as exc:
        finish_tournament(tid, _finish_body(world, "amount", (6000, 1000)), world["owner"])
    assert exc.value.status_code == 422
    assert exc.value.detail["error"] == "payout_mismatch"
    assert exc.value.detail["pool_cents"] == 8000

    tie = FinishIn(mode="amount", values=[4000, 4000],
                   places=[{"player_id": p[0], "place": 1}, {"player_id": p[1], "place": 1}])
    with pytest.raises(HTTPException) as exc:
        finish_tournament(tid, tie, world["owner"])
    assert exc.value.status_code == 422
    assert exc.value.detail["error"] == "tie"
    # Nothing was written by the refused attempts.
    assert _sql(db, "select status from group_tournaments where id = %s", (tid,)) == [("open",)]
    assert _sql(db, "select count(*) from tournament_entrants where tournament_id = %s and finish_place is not null",
                (tid,)) == [(0,)]


@needs_db
def test_finished_tournaments_are_frozen_until_reopened(db, world):
    from api.games_tournaments import CountsIn, EntrantIn, add_entrant, finish_tournament, set_entrant_counts

    tid = _create(world, player_ids=world["players"][:3])
    finish_tournament(tid, _finish_body(world), world["owner"])
    assert _status_of(lambda: set_entrant_counts(
        tid, world["players"][0], CountsIn(reentries=1, addons=0), world["owner"])) == 409
    assert _status_of(lambda: add_entrant(tid, EntrantIn(player_id=world["players"][3]), world["owner"])) == 409
    assert _status_of(lambda: finish_tournament(tid, _finish_body(world), world["owner"])) == 409


@needs_db
def test_mark_paid_is_for_members(db, world):
    from api.games_tournaments import PaidIn, finish_tournament, mark_payout_paid

    tid = _create(world)
    payout_id = finish_tournament(tid, _finish_body(world), world["owner"])["payouts"][0]["id"]
    assert _status_of(lambda: mark_payout_paid(payout_id, PaidIn(paid=True), world["outsider"])) == 404
    assert mark_payout_paid(payout_id, PaidIn(paid=True), world["member"]) == {"status": "paid"}
    assert _sql(db, "select paid_at is not null from tournament_payouts where id = %s", (payout_id,)) == [(True,)]


@needs_db
def test_leaderboard_is_separate_from_cash(db, world):
    from api.games_tournaments import finish_tournament, group_tournament_leaderboard

    before_cash = _sql(db, "select count(*), sum(amount_cents) from session_entries where session_id = %s",
                       (world["sid"],))
    # No finished tournament yet: the settled cash night does not leak in.
    assert group_tournament_leaderboard(world["ga"], world["member"]) == {"rows": [], "tournaments": 0}

    tid = _create(world)
    finish_tournament(tid, _finish_body(world), world["owner"])
    _create(world)  # an open one is ignored too
    board = group_tournament_leaderboard(world["ga"], world["member"])
    rows = {r["player_id"]: r for r in board["rows"]}
    assert board["tournaments"] == 1
    p = world["players"]
    # Ann won the cash night by $50; her tournament profit is $56 − $20 only.
    assert rows[p[0]]["profit_cents"] == 3600
    assert rows[p[1]]["profit_cents"] == 400
    assert rows[p[3]]["profit_cents"] == -2000
    assert sum(r["profit_cents"] for r in rows.values()) == 0
    # And no tournament write touched the cash ledger.
    after_cash = _sql(db, "select count(*), sum(amount_cents) from session_entries where session_id = %s",
                      (world["sid"],))
    assert after_cash == before_cash
    assert _sql(db, "select count(*) from session_settlements") == [(0,)]


@needs_db
def test_rls_members_read_outsiders_see_nothing_nobody_writes(db, world):
    import psycopg

    from api.games_tournaments import finish_tournament

    tid = _create(world)
    finish_tournament(tid, _finish_body(world), world["owner"])

    def as_user(uid, query, params=()):
        with db() as conn:
            with conn.cursor() as cur:
                cur.execute("set local role authenticated")
                cur.execute("select set_config('request.jwt.claim.sub', %s, true)", (uid,))
                cur.execute(query, params)
                rows = cur.fetchall() if cur.description else None
            conn.rollback()
        return rows

    queries = (
        ("select count(*) from group_tournaments where id = %s", 1),
        ("select count(*) from tournament_entrants where tournament_id = %s", 4),
        ("select count(*) from tournament_payouts where tournament_id = %s", 2),
    )
    for who, visible in (("member", True), ("admin", True), ("owner", True),
                         ("outsider", False), ("leaver", False)):
        for q, n in queries:
            assert as_user(world[who], q, (tid,)) == [(n if visible else 0,)], (who, q)

    for stmt, params in (
        ("insert into group_tournaments (group_id, tournament_date, currency, buyin_cents, created_by) "
         "values (%s, '2026-12-06', 'USD', 100, %s)", (world["ga"], world["owner"])),
        ("update tournament_entrants set reentries = 5 where tournament_id = %s", (tid,)),
        ("update tournament_payouts set amount_cents = 1 where tournament_id = %s", (tid,)),
        ("delete from tournament_payouts where tournament_id = %s", (tid,)),
    ):
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            as_user(world["owner"], stmt, params)


@needs_db
def test_schema_refuses_ties_even_from_the_service_role(db, world):
    import psycopg

    tid = _create(world)
    p = world["players"]
    _sql(db, "update tournament_entrants set finish_place = 1 where tournament_id = %s and player_id = %s",
         (tid, p[0]))
    with pytest.raises(psycopg.errors.UniqueViolation):
        _sql(db, "update tournament_entrants set finish_place = 1 where tournament_id = %s and player_id = %s",
             (tid, p[1]))
