"""Clear the eval user's coach cache for the current prompt version (Plan D6).

Only ``user_id = <eval user> and prompt_version = <current>`` is deleted, by
a parameterised query, over ``DATABASE_URL`` from ``.env.localdev``, which
must be loopback. Other users' rows and other versions are untouched.
"""
from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

from localonly import require_loopback

DELETE_SQL = "delete from coach_explanations where user_id = %s and prompt_version = %s"


def delete_eval_rows(dsn: str, user_id: str, prompt_version: str,
                     *, connect: Callable[..., Any] | None = None) -> int:
    """Delete the eval user's rows for ``prompt_version``; return the count."""
    require_loopback("DATABASE_URL", dsn)
    if not prompt_version:
        raise ValueError("prompt_version is required")
    uuid.UUID(user_id)  # ValueError on anything that is not one user id
    if connect is None:
        import psycopg

        connect = psycopg.connect
    with connect(dsn, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute(DELETE_SQL, (user_id, prompt_version))
            count = cur.rowcount
        conn.commit()
    return int(count)
