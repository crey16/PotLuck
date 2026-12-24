"""Home game payment handles (M15 extra, issue #11).

A claimed roster player can store a Venmo username, a Cash App $Cashtag
and/or a PayPal.me name. The settle-up list turns each transfer into a
tap-to-pay link to the payee's handle (lib/games/payments.ts builds the
URLs; this module only stores and validates handles). No money moves
through the app — the link opens the provider, prefilled, and the player
still confirms there and ticks the transfer paid as before.

Who may set a handle: ONLY the user who claimed the roster identity. Not
the group owner, not an admin. A handle is the destination of real money;
anyone else who could write it could point a friend's winnings at their own
account, and the settle-up screen would present that as fact. Guests
(unclaimed rows) have no handles — there is no account whose say-so a
handle would carry. The read policy in migration 0011 repeats this: a
handle is visible only while its author still holds the claim.

Handles are interpolated into URLs, so they are validated here against a
strict ASCII charset per provider before they are stored, and the database
repeats the check as a CHECK constraint. The TypeScript URL builder checks
a third time before it renders a link.

Writes go through this module on the service connection, like every other
games write; RLS on the table is member-SELECT-only. Nothing here touches
training data.
"""
from __future__ import annotations

import re
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field

from api.db import get_connection
from api.deps import current_user_id
from api.games import _membership_role

router = APIRouter()

PAYMENT_PROVIDERS = ("venmo", "cashapp", "paypal")

PROVIDER_LABEL = {"venmo": "Venmo", "cashapp": "Cash App", "paypal": "PayPal"}

# The leading sigil people habitually type, stripped once before matching.
_SIGIL = {"venmo": "@", "cashapp": "$", "paypal": ""}

# Explicit ASCII classes — never \w, which matches non-ASCII letters and
# would let full-width lookalikes through. Mirrored in lib/games/payments.ts
# and in 0011's CHECK constraint; keep all three identical.
#   Venmo:    5-30 of letters, digits, hyphen, underscore (Venmo help centre)
#   Cash App: 1-20 of letters, digits, underscore, at least one letter
#             (Cash App help: <=20 chars, >=1 letter; charset per common
#             usage — no hyphens or dots)
#   PayPal:   1-20 letters and digits (PayPal.Me FAQ)
_PATTERN = {
    "venmo": re.compile(r"[A-Za-z0-9_-]{5,30}"),
    "cashapp": re.compile(r"[A-Za-z0-9_]{1,20}"),
    "paypal": re.compile(r"[A-Za-z0-9]{1,20}"),
}
_HAS_LETTER = re.compile(r"[A-Za-z]")

_RULE = {
    "venmo": "5–30 letters, numbers, hyphens or underscores",
    "cashapp": "up to 20 letters, numbers or underscores, with at least one letter",
    "paypal": "up to 20 letters and numbers",
}


def normalize_handle(provider: str, raw: str) -> str:
    """The stored form of a handle, or ValueError. Trims whitespace and one
    leading sigil (@name, $Cashtag); everything else must already match."""
    if provider not in _PATTERN:
        raise ValueError(f"unknown payment provider: {provider}")
    value = raw.strip()
    sigil = _SIGIL[provider]
    if sigil and value.startswith(sigil):
        value = value[len(sigil):]
    if not _PATTERN[provider].fullmatch(value):
        raise ValueError(
            f"{PROVIDER_LABEL[provider]} handle must be {_RULE[provider]}"
        )
    if provider == "cashapp" and not _HAS_LETTER.search(value):
        raise ValueError(
            f"{PROVIDER_LABEL[provider]} handle must be {_RULE[provider]}"
        )
    return value


def can_set_handles(claimed_by_user_id: str | None, user_id: str) -> bool:
    """Only the claimer. See the module docstring for why the owner may not."""
    return claimed_by_user_id is not None and str(claimed_by_user_id) == user_id


class PaymentHandlesIn(BaseModel):
    """The player's complete handle set. A missing, null or blank provider
    means "none" — PUT replaces the whole set."""

    model_config = ConfigDict(extra="forbid")

    venmo: str | None = Field(default=None, max_length=64)
    cashapp: str | None = Field(default=None, max_length=64)
    paypal: str | None = Field(default=None, max_length=64)


def normalized_handles(body: PaymentHandlesIn) -> dict[str, str]:
    """provider -> stored handle, in PAYMENT_PROVIDERS order, blanks dropped."""
    out: dict[str, str] = {}
    for provider in PAYMENT_PROVIDERS:
        raw = getattr(body, provider)
        if raw is None or not raw.strip():
            continue
        out[provider] = normalize_handle(provider, raw)
    return out


@router.put("/api/games/players/{player_id}/payment-handles")
def put_payment_handles(
    player_id: UUID,
    body: PaymentHandlesIn,
    user_id: str = Depends(current_user_id),
) -> dict[str, Any]:
    try:
        handles = normalized_handles(body)
    except ValueError as e:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(e)) from e
    pid = str(player_id)
    with get_connection() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    select group_id, claimed_by_user_id from group_players
                    where id = %s and archived_at is null
                    """,
                    (pid,),
                )
                row = cur.fetchone()
                if row is None:
                    raise HTTPException(
                        status.HTTP_404_NOT_FOUND, "player not found"
                    )
                group_id, claimed_by = str(row[0]), row[1]
                # Non-membership is a 404, never a 403 (docs/20 rule 7).
                if _membership_role(cur, group_id, user_id) is None:
                    raise HTTPException(
                        status.HTTP_404_NOT_FOUND, "player not found"
                    )
                if not can_set_handles(claimed_by, user_id):
                    raise HTTPException(
                        status.HTTP_403_FORBIDDEN,
                        "only the player who claimed this name can set "
                        "where they get paid",
                    )
                cur.execute(
                    "delete from group_player_payment_handles where player_id = %s",
                    (pid,),
                )
                for provider, handle in handles.items():
                    cur.execute(
                        """
                        insert into group_player_payment_handles
                            (player_id, user_id, provider, handle)
                        values (%s, %s, %s, %s)
                        """,
                        (pid, user_id, provider, handle),
                    )
        except Exception:
            conn.rollback()
            raise
        conn.commit()
    return {"player_id": pid, "handles": handles}
