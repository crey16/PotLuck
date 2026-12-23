"""Home game player self-entry (M15 extra, issue #14, migration 0014).

A player who has claimed their roster row can record their OWN buy-ins,
rebuys, add-ons and cash-outs on a live session, from their own phone,
without the host typing it for them.

The rules, and where each comes from:

- The caller never names a player. The row is resolved from the caller's
  claim (group_players.claimed_by_user_id) in the session's group, and the
  request body forbids a player_id outright — so "enter for someone else"
  is not a check that could be got wrong, it is not expressible.
- The caller must be an active member (non-members and ex-members get the
  same 404 api/games.py gives, so a session id cannot be confirmed by
  guessing), hold a non-archived claim, and already be SEATED.
- NO SELF-SEATING. docs/19: "Banker-owned ledger" and "each night you
  select who from the group's roster is playing" — the host decides who is
  at the table; self-entry layers on top of that choice and never makes
  it. A buy-in from someone the host did not seat is far more likely to be
  the wrong session than a real seat.
- The session must be live (settled and void nights are refused, exactly
  as api/games.py's add_entry refuses them).
- Amounts are positive integer cents up to the same MAX_ENTRY_CENTS the
  ledger form uses; strict, so "6000", 60.5 and true are refused rather
  than coerced. Cash-outs follow the existing ledger rules — any positive
  amount, more than one allowed — and the balance invariant is enforced at
  settle time by api/games.py, unchanged.
- A buy-in after the player already has live money in is stored as a
  rebuy, server-side, so a host and a player entering at once can't both
  file a "buyin".
- Who entered it: session_entries.created_by (NOT NULL since 0010) already
  records the user, on every path. 0014 adds entry_source = 'self' so the
  ledger also says which rule set authorized the row — a fact a later
  claim change can't rewrite. Rows from api/games.py's shared entry form
  are stamped 'ledger' (#42); imports and older rows stay NULL.
- Corrections use the existing void flow in api/games.py unchanged: the
  recorder (this player) or an owner/admin can void a self-entry.

Writes go through here on the service connection; RLS stays member-SELECT
only. Reads live in lib/games/queries/selfentry.ts. STRICT SEPARATION:
nothing here touches XP, streaks, attempts or any training table.
"""
from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

from api.db import get_connection
from api.deps import current_user_id
from api.games import MAX_ENTRY_CENTS, _session_for_member, direction_for_kind

router = APIRouter()

# Vocabulary of session_entries.entry_source (migration 0014). 'ledger' is
# the shared entry form in api/games.py (add_entry, #42); NULL means
# "written by a path that does not record its source" (imports, pre-#42).
ENTRY_SOURCES = ("ledger", "self")
SELF_SOURCE = "self"


class SelfEntryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal["buyin", "rebuy", "addon", "cashout"]
    amount_cents: int = Field(strict=True, ge=1, le=MAX_ENTRY_CENTS)


def decide_self_entry(
    *, session_status: str, claimed_player_id: str | None, seated: bool
) -> str | None:
    """None when the self-entry may be written, else the refusal code.
    A closed night is reported first: nothing about the caller matters."""
    if session_status != "live":
        return "session_not_live"
    if claimed_player_id is None:
        return "no_claim"
    if not seated:
        return "not_seated"
    return None


REFUSALS: dict[str, tuple[int, str]] = {
    "session_not_live": (status.HTTP_409_CONFLICT, "session is not live"),
    "no_claim": (
        status.HTTP_403_FORBIDDEN,
        "claim your player in this group to enter your own buy-ins",
    ),
    "not_seated": (
        status.HTTP_409_CONFLICT,
        "you are not seated in this session — ask the host to add you",
    ),
}


def stored_kind(kind: str, has_live_in: bool) -> str:
    """The first money in is the buy-in; a later one is a rebuy."""
    if kind == "buyin" and has_live_in:
        return "rebuy"
    return kind


@router.post(
    "/api/games/sessions/{session_id}/self-entries",
    status_code=status.HTTP_201_CREATED,
)
def add_self_entry(
    session_id: str, body: SelfEntryIn, user_id: str = Depends(current_user_id)
) -> dict[str, Any]:
    with get_connection() as conn:
        try:
            with conn.cursor() as cur:
                group_id, session_status, _, _ = _session_for_member(
                    cur, session_id, user_id
                )
                cur.execute(
                    """
                    select id::text from group_players
                    where group_id = %s and claimed_by_user_id = %s
                      and archived_at is null
                    """,
                    (group_id, user_id),
                )
                row = cur.fetchone()
                player_id = row[0] if row else None
                seated = False
                if player_id is not None:
                    cur.execute(
                        """
                        select 1 from session_players
                        where session_id = %s and player_id = %s
                        """,
                        (session_id, player_id),
                    )
                    seated = cur.fetchone() is not None
                refusal = decide_self_entry(
                    session_status=session_status,
                    claimed_player_id=player_id,
                    seated=seated,
                )
                if refusal is not None:
                    code, message = REFUSALS[refusal]
                    raise HTTPException(code, message)
                cur.execute(
                    """
                    select exists (
                        select 1 from session_entries
                        where session_id = %s and player_id = %s
                          and direction = 'in' and voided_at is null
                    )
                    """,
                    (session_id, player_id),
                )
                kind = stored_kind(body.kind, bool(cur.fetchone()[0]))
                direction = direction_for_kind(kind)
                cur.execute(
                    """
                    insert into session_entries
                        (session_id, player_id, direction, kind, amount_cents,
                         created_by, entry_source)
                    values (%s, %s, %s, %s, %s, %s, %s)
                    returning id, occurred_at
                    """,
                    (
                        session_id,
                        player_id,
                        direction,
                        kind,
                        body.amount_cents,
                        user_id,
                        SELF_SOURCE,
                    ),
                )
                entry_id, occurred_at = cur.fetchone()
        except Exception:
            conn.rollback()
            raise
        conn.commit()
    return {
        "id": entry_id,
        "player_id": player_id,
        "kind": kind,
        "direction": direction,
        "occurred_at": occurred_at.isoformat(),
    }
