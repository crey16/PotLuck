"""Home game tournaments (#13, migration 0013).

A tournament night in a group: one buy-in price, optional re-entries (each
costs the buy-in again) and an optional fixed-price add-on, finishing
places, and the payouts handed out of the prize pool.

THE PAYOUT MATH LIVES ONLY HERE. Prize pool, percent → cents, the remainder
rule and the check that payouts equal the pool are pure functions in this
module, pinned by api/test_games_tournaments.py. The client parses what the
owner typed and formats what this module returns; it never turns a share
into money, so there is exactly one implementation to be wrong.

The remainder rule: each paid place gets floor(pool × share), then the
leftover cents — always fewer than the number of paid places — go to the
top places one cent each, 1st first. Every place therefore lands within one
cent of its exact share, the payouts sum to the pool exactly, and the order
never inverts (a lower place can never be paid more than a higher one).

Who pays whom: the bank. Everyone pays their buy-ins, re-entries and
add-ons into one pool before the cards are in the air, and the organizer
holds it; payouts come out of that pool to the finishers. There are no
player-to-player debts to net, so the cash settlement algorithms in
api/games.py (which net out player balances) are deliberately not reused:
running them over buy-ins that were already paid at the door would invent
debts nobody owes. Each payout row is "the bank owes this finisher X", with
the same mark-as-paid checkbox as cash.

Ties: refused. A finishing place belongs to one player (the schema enforces
it too). A chop is recorded as a fixed-amount structure — e.g. 1st and 2nd
at $500 each — which is what actually happened at the table.

The results leaderboard (ITM, wins, best finish, profit) is recomputed from
the raw tournament rows on every request and never stored. It reads no cash
table and the cash leaderboard reads no tournament table; the two are never
mixed.

Writes go through here on the service connection; raw reads go direct from
Supabase under member-SELECT-only RLS (lib/games/queries/tournaments.ts).
STRICT SEPARATION: nothing here touches XP, streaks, attempts or any
training table.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator

from api.db import get_connection
from api.deps import current_user_id
from api.games import _membership_role, can_manage

router = APIRouter()

PAYOUT_MODES = ("percent", "amount")
MAX_BUYIN_CENTS = 1_000_000  # $10k a bullet; with the caps below the
MAX_REENTRIES = 20           # worst-case pool still fits an int4 column
MAX_ADDONS = 5
MAX_ENTRANTS = 60
FULL_BP = 10_000  # 100% in basis points


# ---------------------------------------------------------------------
# Money (pure)
# ---------------------------------------------------------------------

class PayoutError(ValueError):
    """A structure or set of places the API refuses, with a stable code."""

    def __init__(self, code: str, detail: dict[str, Any] | None = None):
        super().__init__(code)
        self.code = code
        self.detail = detail or {"error": code}


@dataclass(frozen=True)
class EntrantCost:
    player_id: str
    reentries: int
    addons: int


def entrant_paid_in_cents(
    buyin_cents: int, addon_cents: int | None, *, reentries: int, addons: int
) -> int:
    """Everything one player put into the pool: 1 + re-entries bullets at
    the buy-in, plus add-ons at the add-on price."""
    if addons and addon_cents is None:
        raise PayoutError("no_addon")
    return buyin_cents * (1 + reentries) + (addon_cents or 0) * addons


def prize_pool_cents(
    buyin_cents: int, addon_cents: int | None, entrants: list[EntrantCost]
) -> int:
    """The pool is derived from the entrant rows, never stored. No rake:
    a home game pays out everything that went in."""
    return sum(
        entrant_paid_in_cents(
            buyin_cents, addon_cents, reentries=e.reentries, addons=e.addons
        )
        for e in entrants
    )


def resolve_payouts(pool_cents: int, mode: str, values: list[int]) -> list[int]:
    """Cents per paid place, 1st first, summing to the pool exactly.

    `values` are basis points per place (mode "percent", must total 100%)
    or cents per place (mode "amount", must total the pool). Places may tie
    in value (a chop) but may not increase down the list."""
    if not values:
        raise PayoutError("empty")
    if any(v <= 0 for v in values):
        raise PayoutError("non_positive")
    if any(later > earlier for earlier, later in zip(values, values[1:])):
        raise PayoutError("increasing")
    if pool_cents <= 0:
        raise PayoutError("empty_pool")

    if mode == "amount":
        total = sum(values)
        if total != pool_cents:
            raise PayoutError(
                "payout_mismatch",
                {
                    "error": "payout_mismatch",
                    "pool_cents": pool_cents,
                    "payout_total_cents": total,
                },
            )
        return list(values)

    if mode != "percent":
        raise PayoutError("bad_mode")
    if sum(values) != FULL_BP:
        raise PayoutError(
            "percent_total",
            {"error": "percent_total", "total_bp": sum(values)},
        )
    amounts = [pool_cents * bp // FULL_BP for bp in values]
    leftover = pool_cents - sum(amounts)  # 0 <= leftover < len(values)
    for i in range(leftover):
        amounts[i] += 1
    if any(a <= 0 for a in amounts):
        # Never pay a "$0.00 prize"; only a pool of a few cents gets here.
        raise PayoutError("zero_payout")
    return amounts


def validate_places(
    places: dict[str, int], entrant_ids: set[str], *, paid_places: int
) -> str | None:
    """None when the finishing places can carry `paid_places` payouts, else
    an error code. Ties are refused explicitly."""
    n = len(entrant_ids)
    if any(pid not in entrant_ids for pid in places):
        return "not_entrant"
    if any(not 1 <= place <= n for place in places.values()):
        return "bad_place"
    if len(set(places.values())) != len(places):
        return "tie"
    if paid_places > n:
        return "too_many_paid"
    filled = set(places.values())
    if any(place not in filled for place in range(1, paid_places + 1)):
        return "unfilled_place"
    return None


def tournament_leaderboard(tournaments: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Results across FINISHED tournaments, recomputed from raw rows.

    Each tournament: {buyin_cents, addon_cents, entrants: [{player_id,
    reentries, addons, finish_place}], payouts: [{player_id, place,
    amount_cents}]}. Takes no cash input by construction."""
    rows: dict[str, dict[str, Any]] = {}
    for t in tournaments:
        won: dict[str, int] = {}
        for p in t["payouts"]:
            won[p["player_id"]] = won.get(p["player_id"], 0) + p["amount_cents"]
        for e in t["entrants"]:
            pid = e["player_id"]
            row = rows.setdefault(
                pid,
                {
                    "player_id": pid,
                    "tournaments": 0,
                    "itm": 0,
                    "wins": 0,
                    "best_finish": None,
                    "paid_in_cents": 0,
                    "won_cents": 0,
                    "profit_cents": 0,
                },
            )
            row["tournaments"] += 1
            row["paid_in_cents"] += entrant_paid_in_cents(
                t["buyin_cents"],
                t["addon_cents"],
                reentries=e["reentries"],
                addons=e["addons"],
            )
            if pid in won:
                row["itm"] += 1
                row["won_cents"] += won[pid]
            place = e["finish_place"]
            if place == 1:
                row["wins"] += 1
            if place is not None and (
                row["best_finish"] is None or place < row["best_finish"]
            ):
                row["best_finish"] = place
    for row in rows.values():
        row["profit_cents"] = row["won_cents"] - row["paid_in_cents"]
    return sorted(
        rows.values(),
        key=lambda r: (-r["profit_cents"], -r["itm"], -r["wins"], r["player_id"]),
    )


# ---------------------------------------------------------------------
# Request bodies
# ---------------------------------------------------------------------

class TournamentCreateIn(BaseModel):
    tournament_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    buyin_cents: int = Field(ge=1, le=MAX_BUYIN_CENTS)
    addon_cents: int | None = Field(default=None, ge=1, le=MAX_BUYIN_CENTS)
    player_ids: list[str] = Field(min_length=1, max_length=MAX_ENTRANTS)
    name: str | None = Field(default=None, max_length=80)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return " ".join(value.split()) or None


class EntrantIn(BaseModel):
    player_id: str = Field(min_length=1)


class CountsIn(BaseModel):
    reentries: int = Field(ge=0, le=MAX_REENTRIES)
    addons: int = Field(ge=0, le=MAX_ADDONS)


class PayoutStructureIn(BaseModel):
    mode: Literal["percent", "amount"]
    values: list[int] = Field(min_length=1, max_length=MAX_ENTRANTS)


class PlaceIn(BaseModel):
    player_id: str = Field(min_length=1)
    place: int = Field(ge=1, le=MAX_ENTRANTS)


class FinishIn(PayoutStructureIn):
    places: list[PlaceIn] = Field(min_length=1, max_length=MAX_ENTRANTS)


class PaidIn(BaseModel):
    paid: bool


# ---------------------------------------------------------------------
# Guards. Non-membership is always a 404, never a 403 (docs/19).
# ---------------------------------------------------------------------

def _is_uuid(value: str) -> bool:
    try:
        uuid.UUID(value)
    except (ValueError, AttributeError):
        return False
    return True


def _require_member(cur: Any, group_id: str, user_id: str) -> str:
    role = _membership_role(cur, group_id, user_id) if _is_uuid(group_id) else None
    if role is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "group not found")
    return role


def _tournament_for_member(cur: Any, tournament_id: str, user_id: str) -> dict[str, Any]:
    if not _is_uuid(tournament_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "tournament not found")
    cur.execute(
        """
        select group_id::text, status, buyin_cents, addon_cents, payout_mode
        from group_tournaments where id = %s
        """,
        (tournament_id,),
    )
    row = cur.fetchone()
    role = _membership_role(cur, row[0], user_id) if row else None
    if role is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "tournament not found")
    return {
        "group_id": row[0],
        "status": row[1],
        "buyin_cents": row[2],
        "addon_cents": row[3],
        "payout_mode": row[4],
        "role": role,
    }


def _require_open(t: dict[str, Any]) -> None:
    if t["status"] != "open":
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "tournament is not open — reopen it to change results",
        )


def _require_manager(t: dict[str, Any], action: str) -> None:
    if not can_manage(t["role"]):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, f"owners and admins {action}"
        )


def _fetch_entrants(cur: Any, tournament_id: str) -> list[dict[str, Any]]:
    cur.execute(
        """
        select player_id::text, reentries, addons, finish_place
        from tournament_entrants where tournament_id = %s
        order by finish_place nulls last, id
        """,
        (tournament_id,),
    )
    return [
        {"player_id": r[0], "reentries": r[1], "addons": r[2], "finish_place": r[3]}
        for r in cur.fetchall()
    ]


def _pool(t: dict[str, Any], entrants: list[dict[str, Any]]) -> int:
    return prize_pool_cents(
        t["buyin_cents"],
        t["addon_cents"],
        [EntrantCost(e["player_id"], e["reentries"], e["addons"]) for e in entrants],
    )


def _resolve_or_422(pool: int, mode: str, values: list[int]) -> list[int]:
    try:
        return resolve_payouts(pool, mode, values)
    except PayoutError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, exc.detail) from exc


def _roster_player_or_404(cur: Any, group_id: str, player_id: str) -> None:
    if not _is_uuid(player_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "player not on the roster")
    cur.execute(
        """
        select 1 from group_players
        where id = %s and group_id = %s and archived_at is null
        """,
        (player_id, group_id),
    )
    if cur.fetchone() is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "player not on the roster")


# ---------------------------------------------------------------------
# Tournaments and entrants
# ---------------------------------------------------------------------

@router.post(
    "/api/games/groups/{group_id}/tournaments",
    status_code=status.HTTP_201_CREATED,
)
def create_tournament(
    group_id: str, body: TournamentCreateIn, user_id: str = Depends(current_user_id)
) -> dict[str, Any]:
    """Any member may open a tournament night, as any member may start a
    cash session; finishing it (places and payouts) is for managers."""
    player_ids = list(dict.fromkeys(body.player_ids))
    with get_connection() as conn:
        try:
            with conn.cursor() as cur:
                _require_member(cur, group_id, user_id)
                if not all(_is_uuid(p) for p in player_ids):
                    raise HTTPException(
                        status.HTTP_422_UNPROCESSABLE_ENTITY,
                        "every player must be on this group's active roster",
                    )
                cur.execute(
                    """
                    select count(*) from group_players
                    where group_id = %s and archived_at is null
                      and id = any(%s::uuid[])
                    """,
                    (group_id, player_ids),
                )
                if cur.fetchone()[0] != len(player_ids):
                    raise HTTPException(
                        status.HTTP_422_UNPROCESSABLE_ENTITY,
                        "every player must be on this group's active roster",
                    )
                cur.execute("select currency from poker_groups where id = %s", (group_id,))
                currency = cur.fetchone()[0]
                cur.execute(
                    """
                    insert into group_tournaments
                        (group_id, tournament_date, name, currency,
                         buyin_cents, addon_cents, created_by)
                    values (%s, %s, %s, %s, %s, %s, %s)
                    returning id
                    """,
                    (
                        group_id,
                        body.tournament_date,
                        body.name,
                        currency,
                        body.buyin_cents,
                        body.addon_cents,
                        user_id,
                    ),
                )
                tournament_id = str(cur.fetchone()[0])
                for pid in player_ids:
                    cur.execute(
                        """
                        insert into tournament_entrants (tournament_id, player_id)
                        values (%s, %s)
                        """,
                        (tournament_id, pid),
                    )
        except Exception:
            conn.rollback()
            raise
        conn.commit()
    return {"id": tournament_id}


@router.post(
    "/api/games/tournaments/{tournament_id}/entrants",
    status_code=status.HTTP_201_CREATED,
)
def add_entrant(
    tournament_id: str, body: EntrantIn, user_id: str = Depends(current_user_id)
) -> dict[str, Any]:
    with get_connection() as conn:
        try:
            with conn.cursor() as cur:
                t = _tournament_for_member(cur, tournament_id, user_id)
                _require_open(t)
                _roster_player_or_404(cur, t["group_id"], body.player_id)
                cur.execute(
                    "select count(*) from tournament_entrants where tournament_id = %s",
                    (tournament_id,),
                )
                if cur.fetchone()[0] >= MAX_ENTRANTS:
                    raise HTTPException(
                        status.HTTP_409_CONFLICT,
                        f"a tournament seats at most {MAX_ENTRANTS} players",
                    )
                cur.execute(
                    """
                    insert into tournament_entrants (tournament_id, player_id)
                    values (%s, %s)
                    on conflict (tournament_id, player_id) do nothing
                    """,
                    (tournament_id, body.player_id),
                )
        except Exception:
            conn.rollback()
            raise
        conn.commit()
    return {"status": "entered"}


@router.post("/api/games/tournaments/{tournament_id}/entrants/{player_id}/counts")
def set_entrant_counts(
    tournament_id: str,
    player_id: str,
    body: CountsIn,
    user_id: str = Depends(current_user_id),
) -> dict[str, Any]:
    """Set (not increment) a player's re-entries and add-ons, so a retried
    request can never double-charge anyone."""
    with get_connection() as conn:
        try:
            with conn.cursor() as cur:
                t = _tournament_for_member(cur, tournament_id, user_id)
                _require_open(t)
                if body.addons and t["addon_cents"] is None:
                    raise HTTPException(
                        status.HTTP_422_UNPROCESSABLE_ENTITY,
                        "this tournament has no add-on",
                    )
                if not _is_uuid(player_id):
                    raise HTTPException(status.HTTP_404_NOT_FOUND, "player is not entered")
                cur.execute(
                    """
                    update tournament_entrants set reentries = %s, addons = %s
                    where tournament_id = %s and player_id = %s
                    """,
                    (body.reentries, body.addons, tournament_id, player_id),
                )
                if cur.rowcount == 0:
                    raise HTTPException(status.HTTP_404_NOT_FOUND, "player is not entered")
        except Exception:
            conn.rollback()
            raise
        conn.commit()
    return {"status": "updated", "reentries": body.reentries, "addons": body.addons}


@router.post("/api/games/tournaments/{tournament_id}/entrants/{player_id}/remove")
def remove_entrant(
    tournament_id: str, player_id: str, user_id: str = Depends(current_user_id)
) -> dict[str, Any]:
    """Taking a player out changes the pool, so it is a manager's call."""
    with get_connection() as conn:
        try:
            with conn.cursor() as cur:
                t = _tournament_for_member(cur, tournament_id, user_id)
                _require_manager(t, "remove entrants")
                _require_open(t)
                if not _is_uuid(player_id):
                    raise HTTPException(status.HTTP_404_NOT_FOUND, "player is not entered")
                cur.execute(
                    """
                    delete from tournament_entrants
                    where tournament_id = %s and player_id = %s
                    """,
                    (tournament_id, player_id),
                )
                if cur.rowcount == 0:
                    raise HTTPException(status.HTTP_404_NOT_FOUND, "player is not entered")
        except Exception:
            conn.rollback()
            raise
        conn.commit()
    return {"status": "removed"}


@router.get("/api/games/tournaments/{tournament_id}/summary")
def tournament_summary(
    tournament_id: str, user_id: str = Depends(current_user_id)
) -> dict[str, Any]:
    """The tournament's money, computed here so the client never sums it:
    the pool and what each entrant paid in, won and netted."""
    with get_connection() as conn:
        with conn.cursor() as cur:
            t = _tournament_for_member(cur, tournament_id, user_id)
            entrants = _fetch_entrants(cur, tournament_id)
            cur.execute(
                """
                select player_id::text, amount_cents from tournament_payouts
                where tournament_id = %s
                """,
                (tournament_id,),
            )
            won = {r[0]: r[1] for r in cur.fetchall()}
        conn.commit()
    finished = t["status"] == "finished"
    out = []
    for e in entrants:
        paid_in = entrant_paid_in_cents(
            t["buyin_cents"], t["addon_cents"],
            reentries=e["reentries"], addons=e["addons"],
        )
        out.append(
            {
                **e,
                "entries": 1 + e["reentries"],
                "paid_in_cents": paid_in,
                "won_cents": won.get(e["player_id"], 0) if finished else None,
                "profit_cents": won.get(e["player_id"], 0) - paid_in if finished else None,
            }
        )
    return {
        "status": t["status"],
        "prize_pool_cents": _pool(t, entrants),
        "entries": sum(e["entries"] for e in out),
        "entrants": out,
    }


# ---------------------------------------------------------------------
# Payouts
# ---------------------------------------------------------------------

def _payout_rows(mode: str, values: list[int], amounts: list[int]) -> list[dict[str, Any]]:
    return [
        {
            "place": i + 1,
            "amount_cents": amount,
            "share_bp": values[i] if mode == "percent" else None,
        }
        for i, amount in enumerate(amounts)
    ]


@router.post("/api/games/tournaments/{tournament_id}/payout-preview")
def payout_preview(
    tournament_id: str, body: PayoutStructureIn, user_id: str = Depends(current_user_id)
) -> dict[str, Any]:
    """What a structure pays against the current pool, without writing."""
    with get_connection() as conn:
        with conn.cursor() as cur:
            t = _tournament_for_member(cur, tournament_id, user_id)
            entrants = _fetch_entrants(cur, tournament_id)
        conn.commit()
    pool = _pool(t, entrants)
    if len(body.values) > len(entrants):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY, {"error": "too_many_paid"}
        )
    amounts = _resolve_or_422(pool, body.mode, body.values)
    return {"prize_pool_cents": pool, "payouts": _payout_rows(body.mode, body.values, amounts)}


@router.post("/api/games/tournaments/{tournament_id}/finish")
def finish_tournament(
    tournament_id: str, body: FinishIn, user_id: str = Depends(current_user_id)
) -> dict[str, Any]:
    """Record finishing places and the payout structure in one step. The
    payouts are resolved here, checked against the pool to the cent, and
    stored as what the bank owes each finisher."""
    with get_connection() as conn:
        try:
            with conn.cursor() as cur:
                t = _tournament_for_member(cur, tournament_id, user_id)
                _require_manager(t, "record results")
                _require_open(t)
                places: dict[str, int] = {}
                for p in body.places:
                    if p.player_id in places:
                        raise HTTPException(
                            status.HTTP_422_UNPROCESSABLE_ENTITY,
                            {"error": "duplicate_player"},
                        )
                    places[p.player_id] = p.place
                entrants = _fetch_entrants(cur, tournament_id)
                pool = _pool(t, entrants)
                code = validate_places(
                    places,
                    {e["player_id"] for e in entrants},
                    paid_places=len(body.values),
                )
                if code is not None:
                    raise HTTPException(
                        status.HTTP_422_UNPROCESSABLE_ENTITY, {"error": code}
                    )
                amounts = _resolve_or_422(pool, body.mode, body.values)
                by_place = {place: pid for pid, place in places.items()}

                cur.execute(
                    "update tournament_entrants set finish_place = null where tournament_id = %s",
                    (tournament_id,),
                )
                for pid, place in places.items():
                    cur.execute(
                        """
                        update tournament_entrants set finish_place = %s
                        where tournament_id = %s and player_id = %s
                        """,
                        (place, tournament_id, pid),
                    )
                rows = _payout_rows(body.mode, body.values, amounts)
                for row in rows:
                    row["player_id"] = by_place[row["place"]]
                    cur.execute(
                        """
                        insert into tournament_payouts
                            (tournament_id, place, player_id, amount_cents, share_bp)
                        values (%s, %s, %s, %s, %s)
                        returning id
                        """,
                        (
                            tournament_id,
                            row["place"],
                            row["player_id"],
                            row["amount_cents"],
                            row["share_bp"],
                        ),
                    )
                    row["id"] = cur.fetchone()[0]
                cur.execute(
                    """
                    update group_tournaments
                    set status = 'finished', payout_mode = %s, finished_at = now()
                    where id = %s
                    """,
                    (body.mode, tournament_id),
                )
        except Exception:
            conn.rollback()
            raise
        conn.commit()
    return {"status": "finished", "prize_pool_cents": pool, "payouts": rows}


@router.post("/api/games/tournaments/{tournament_id}/reopen")
def reopen_tournament(
    tournament_id: str, user_id: str = Depends(current_user_id)
) -> dict[str, Any]:
    """The correct-it-later path, as for cash: drop the payouts and places,
    fix the entrants, finish again."""
    with get_connection() as conn:
        try:
            with conn.cursor() as cur:
                t = _tournament_for_member(cur, tournament_id, user_id)
                _require_manager(t, "reopen tournaments")
                if t["status"] != "finished":
                    raise HTTPException(
                        status.HTTP_409_CONFLICT, "only finished tournaments reopen"
                    )
                cur.execute(
                    "delete from tournament_payouts where tournament_id = %s",
                    (tournament_id,),
                )
                cur.execute(
                    "update tournament_entrants set finish_place = null where tournament_id = %s",
                    (tournament_id,),
                )
                cur.execute(
                    """
                    update group_tournaments
                    set status = 'open', payout_mode = null, finished_at = null
                    where id = %s
                    """,
                    (tournament_id,),
                )
        except Exception:
            conn.rollback()
            raise
        conn.commit()
    return {"status": "open"}


@router.post("/api/games/tournaments/{tournament_id}/void")
def void_tournament(
    tournament_id: str, user_id: str = Depends(current_user_id)
) -> dict[str, Any]:
    """A night entered by mistake is voided, not deleted, and drops out of
    the results leaderboard."""
    with get_connection() as conn:
        try:
            with conn.cursor() as cur:
                t = _tournament_for_member(cur, tournament_id, user_id)
                _require_manager(t, "void tournaments")
                _require_open(t)
                cur.execute(
                    "update group_tournaments set status = 'void' where id = %s",
                    (tournament_id,),
                )
        except Exception:
            conn.rollback()
            raise
        conn.commit()
    return {"status": "void"}


@router.post("/api/games/tournament-payouts/{payout_id}/paid")
def mark_payout_paid(
    payout_id: int, body: PaidIn, user_id: str = Depends(current_user_id)
) -> dict[str, Any]:
    """The same mark-as-paid checkbox as cash settlements, open to any
    member; no money moves through the app."""
    with get_connection() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "select tournament_id::text from tournament_payouts where id = %s",
                    (payout_id,),
                )
                row = cur.fetchone()
                if row is None:
                    raise HTTPException(status.HTTP_404_NOT_FOUND, "payout not found")
                try:
                    _tournament_for_member(cur, row[0], user_id)
                except HTTPException as exc:
                    raise HTTPException(
                        status.HTTP_404_NOT_FOUND, "payout not found"
                    ) from exc
                cur.execute(
                    """
                    update tournament_payouts
                    set paid_at = case when %s then now() else null end
                    where id = %s
                    """,
                    (body.paid, payout_id),
                )
        except Exception:
            conn.rollback()
            raise
        conn.commit()
    return {"status": "paid" if body.paid else "unpaid"}


# ---------------------------------------------------------------------
# Results leaderboard
# ---------------------------------------------------------------------

@router.get("/api/games/groups/{group_id}/tournaments/leaderboard")
def group_tournament_leaderboard(
    group_id: str, user_id: str = Depends(current_user_id)
) -> dict[str, Any]:
    """Finished tournaments only (an open night is half-written, a void one
    never happened). Reads the three tournament tables and nothing else."""
    with get_connection() as conn:
        with conn.cursor() as cur:
            _require_member(cur, group_id, user_id)
            cur.execute(
                """
                select id::text, buyin_cents, addon_cents from group_tournaments
                where group_id = %s and status = 'finished'
                """,
                (group_id,),
            )
            nights = {
                r[0]: {
                    "id": r[0],
                    "buyin_cents": r[1],
                    "addon_cents": r[2],
                    "entrants": [],
                    "payouts": [],
                }
                for r in cur.fetchall()
            }
            if nights:
                ids = list(nights)
                cur.execute(
                    """
                    select tournament_id::text, player_id::text, reentries,
                           addons, finish_place
                    from tournament_entrants where tournament_id = any(%s::uuid[])
                    """,
                    (ids,),
                )
                for tid, pid, re_, ad, place in cur.fetchall():
                    nights[tid]["entrants"].append(
                        {"player_id": pid, "reentries": re_, "addons": ad, "finish_place": place}
                    )
                cur.execute(
                    """
                    select tournament_id::text, player_id::text, place, amount_cents
                    from tournament_payouts where tournament_id = any(%s::uuid[])
                    """,
                    (ids,),
                )
                for tid, pid, place, amount in cur.fetchall():
                    nights[tid]["payouts"].append(
                        {"player_id": pid, "place": place, "amount_cents": amount}
                    )
        conn.commit()
    return {
        "rows": tournament_leaderboard(list(nights.values())),
        "tournaments": len(nights),
    }
