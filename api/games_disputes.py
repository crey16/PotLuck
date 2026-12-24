"""Disputes on home-game ledger entries (#12, migration 0012).

Any active group member can flag a session entry as wrong with a short
reason. A group manager (owner or admin — the same people who can void an
entry or reopen a settled session, i.e. the people who can act on the
ruling) resolves it as upheld or rejected with an optional note; the member
who raised it can withdraw it instead.

What a dispute never does:

- It never edits the ledger. If the entry really is wrong it is corrected
  through the existing void / re-enter flow in api/games.py, and an upheld
  ruling links to the replacement entry. That is why "upheld" requires the
  disputed entry to be voided already: a ruling that says "this entry is
  wrong" next to a ledger that still counts it would be a lie.
- It never edits history. The dispute row and its ruling are both
  append-only (migration 0012 enforces it with triggers); "open" means "no
  ruling row" and is derived, never stored.
- It never blocks settlement. Settle-up stays exactly as api/games.py
  defines it; the session view warns about open disputes instead. Settling
  only ever counts non-voided entries, so an open dispute changes no
  number; a settled session can be reopened by a manager to apply an
  upheld ruling; and a blocking dispute would let any one member veto the
  night's payout ("settle each night", docs/19).

Writes go through here on the service connection; reads go direct from
Supabase under member-SELECT-only RLS (lib/games/queries/disputes.ts).
STRICT SEPARATION: nothing here touches XP, streaks, attempts or any
training table.
"""
from __future__ import annotations

from typing import Any, Literal

import psycopg
from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field, field_validator

from api.db import get_connection
from api.deps import current_user_id
from api.games import _session_for_member, can_manage

router = APIRouter()

OUTCOMES = ("upheld", "rejected", "withdrawn")
REASON_MIN = 3
REASON_MAX = 280
NOTE_MAX = 280
# Abuse sanity: one member cannot bury a night under flags.
MAX_OPEN_PER_USER_PER_SESSION = 10


def clean_text(text: str) -> str:
    """Collapse runs of whitespace so the length limit measures words, not
    padding."""
    return " ".join(text.split())


# ---------------------------------------------------------------------
# Request bodies
# ---------------------------------------------------------------------

class DisputeIn(BaseModel):
    reason: str

    @field_validator("reason")
    @classmethod
    def _reason(cls, value: str) -> str:
        value = clean_text(value)
        if not REASON_MIN <= len(value) <= REASON_MAX:
            raise ValueError(
                f"reason must be {REASON_MIN}–{REASON_MAX} characters"
            )
        return value


class ResolveIn(BaseModel):
    outcome: Literal["upheld", "rejected", "withdrawn"]
    note: str | None = None
    replacement_entry_id: int | None = Field(default=None, ge=1)

    @field_validator("note")
    @classmethod
    def _note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = clean_text(value)
        if len(value) > NOTE_MAX:
            raise ValueError(f"note must be at most {NOTE_MAX} characters")
        return value or None


# ---------------------------------------------------------------------
# Decisions (pure)
# ---------------------------------------------------------------------

def decide_raise(
    *,
    session_status: str,
    entry_voided: bool,
    has_open_by_user: bool,
    open_by_user_in_session: int,
) -> str | None:
    """None when the caller may raise a dispute, else an error code.
    Membership is checked before this (a non-member gets a 404)."""
    if session_status == "void":
        return "session_void"
    if entry_voided:
        return "entry_voided"
    if has_open_by_user:
        return "duplicate_open"
    if open_by_user_in_session >= MAX_OPEN_PER_USER_PER_SESSION:
        return "too_many_open"
    return None


def decide_resolve(
    *,
    already_resolved: bool,
    outcome: str,
    role: str | None,
    is_raiser: bool,
    entry_voided: bool,
    replacement: dict[str, bool] | None,
) -> str | None:
    """None when the caller may record this ruling, else an error code.

    `replacement` describes the proposed replacement entry, if any:
    {same_session, voided, is_disputed_entry}."""
    if already_resolved:
        return "already_resolved"
    if outcome == "withdrawn":
        if not is_raiser:
            return "forbidden"
    elif not can_manage(role):
        return "forbidden"
    if replacement is not None and outcome != "upheld":
        return "replacement_not_upheld"
    if outcome == "upheld":
        if not entry_voided:
            return "uphold_needs_void"
        if replacement is not None and (
            not replacement["same_session"]
            or replacement["voided"]
            or replacement["is_disputed_entry"]
        ):
            return "bad_replacement"
    return None


_ERRORS: dict[str, tuple[int, str]] = {
    "session_void": (status.HTTP_409_CONFLICT, "this session was voided"),
    "entry_voided": (
        status.HTTP_409_CONFLICT,
        "that entry is already voided — there is nothing left to dispute",
    ),
    "duplicate_open": (
        status.HTTP_409_CONFLICT,
        "you already have an open dispute on that entry",
    ),
    "too_many_open": (
        status.HTTP_409_CONFLICT,
        f"you have {MAX_OPEN_PER_USER_PER_SESSION} open disputes in this "
        "session — wait for a ruling on some of them",
    ),
    "already_resolved": (
        status.HTTP_409_CONFLICT,
        "this dispute has already been resolved",
    ),
    "forbidden": (
        status.HTTP_403_FORBIDDEN,
        "owners and admins rule on disputes; only the member who raised one "
        "can withdraw it",
    ),
    "uphold_needs_void": (
        status.HTTP_409_CONFLICT,
        "void the disputed entry (and re-enter the right amount) before "
        "upholding — a ruling never edits the ledger",
    ),
    "bad_replacement": (
        422,
        "the replacement must be a live entry in the same session",
    ),
    "replacement_not_upheld": (
        422,
        "only an upheld dispute links a replacement entry",
    ),
}


def _fail(code: str) -> HTTPException:
    status_code, message = _ERRORS[code]
    return HTTPException(status_code, message)


# ---------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------

@router.post(
    "/api/games/entries/{entry_id}/disputes",
    status_code=status.HTTP_201_CREATED,
)
def raise_dispute(
    entry_id: int, body: DisputeIn, user_id: str = Depends(current_user_id)
) -> dict[str, Any]:
    with get_connection() as conn:
        try:
            with conn.cursor() as cur:
                # FOR UPDATE serialises concurrent flags on one entry, so the
                # one-open-dispute-per-member check below cannot race.
                cur.execute(
                    """
                    select session_id, voided_at from session_entries
                    where id = %s for update
                    """,
                    (entry_id,),
                )
                row = cur.fetchone()
                if row is None:
                    raise HTTPException(status.HTTP_404_NOT_FOUND, "entry not found")
                session_id, voided_at = str(row[0]), row[1]
                try:
                    _, session_status, _, _ = _session_for_member(
                        cur, session_id, user_id
                    )
                except HTTPException:
                    # Same answer as a missing entry: an id from another
                    # group must not be confirmable by guessing.
                    raise HTTPException(
                        status.HTTP_404_NOT_FOUND, "entry not found"
                    ) from None
                cur.execute(
                    """
                    select
                      count(*) filter (where d.entry_id = %s),
                      count(*)
                    from entry_disputes d
                    where d.session_id = %s and d.raised_by = %s
                      and not exists (
                        select 1 from entry_dispute_resolutions r
                        where r.dispute_id = d.id
                      )
                    """,
                    (entry_id, session_id, user_id),
                )
                open_on_entry, open_in_session = cur.fetchone()
                code = decide_raise(
                    session_status=session_status,
                    entry_voided=voided_at is not None,
                    has_open_by_user=open_on_entry > 0,
                    open_by_user_in_session=open_in_session,
                )
                if code:
                    raise _fail(code)
                cur.execute(
                    """
                    insert into entry_disputes
                        (entry_id, session_id, raised_by, reason)
                    values (%s, %s, %s, %s)
                    returning id, created_at
                    """,
                    (entry_id, session_id, user_id, body.reason),
                )
                dispute_id, created_at = cur.fetchone()
        except Exception:
            conn.rollback()
            raise
        conn.commit()
    return {
        "id": dispute_id,
        "status": "open",
        "created_at": created_at.isoformat(),
    }


@router.post("/api/games/disputes/{dispute_id}/resolve")
def resolve_dispute(
    dispute_id: int, body: ResolveIn, user_id: str = Depends(current_user_id)
) -> dict[str, Any]:
    with get_connection() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select d.session_id, d.entry_id, d.raised_by::text,
                           e.voided_at,
                           exists (select 1 from entry_dispute_resolutions r
                                   where r.dispute_id = d.id)
                    from entry_disputes d
                    join session_entries e on e.id = d.entry_id
                    where d.id = %s
                    for update of d
                    """,
                    (dispute_id,),
                )
                row = cur.fetchone()
                if row is None:
                    raise HTTPException(
                        status.HTTP_404_NOT_FOUND, "dispute not found"
                    )
                session_id, entry_id, raised_by, voided_at, resolved = (
                    str(row[0]), row[1], row[2], row[3], row[4],
                )
                try:
                    _, _, _, role = _session_for_member(cur, session_id, user_id)
                except HTTPException:
                    raise HTTPException(
                        status.HTTP_404_NOT_FOUND, "dispute not found"
                    ) from None

                replacement: dict[str, bool] | None = None
                if body.replacement_entry_id is not None:
                    cur.execute(
                        "select session_id::text, voided_at from session_entries where id = %s",
                        (body.replacement_entry_id,),
                    )
                    rep = cur.fetchone()
                    replacement = {
                        "same_session": rep is not None and rep[0] == session_id,
                        "voided": rep is not None and rep[1] is not None,
                        "is_disputed_entry": body.replacement_entry_id == entry_id,
                    }

                code = decide_resolve(
                    already_resolved=resolved,
                    outcome=body.outcome,
                    role=role,
                    is_raiser=raised_by == user_id,
                    entry_voided=voided_at is not None,
                    replacement=replacement,
                )
                if code:
                    raise _fail(code)
                try:
                    cur.execute(
                        """
                        insert into entry_dispute_resolutions
                            (dispute_id, outcome, note, replacement_entry_id,
                             resolved_by)
                        values (%s, %s, %s, %s, %s)
                        """,
                        (
                            dispute_id,
                            body.outcome,
                            body.note,
                            body.replacement_entry_id,
                            user_id,
                        ),
                    )
                except psycopg.errors.UniqueViolation:
                    raise _fail("already_resolved") from None
        except Exception:
            conn.rollback()
            raise
        conn.commit()
    return {"id": dispute_id, "status": body.outcome}
