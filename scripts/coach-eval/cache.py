"""Clear the eval user's coach cache for the current prompt version (Plan D6).

Only the eval user's rows for the current ``PROMPT_VERSION`` AND the seeded
eval decisions are deleted, by a parameterised query (narrower than Plan D6's
user + version: other work using the same local test user keeps its cache), over ``DATABASE_URL`` from ``.env.localdev``, which
must be loopback. Other users' rows and other versions are untouched.
"""
from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

from localonly import require_loopback

DELETE_SQL = (
    "delete from coach_explanations where user_id = %s and prompt_version = %s"
    " and decision_id = any(%s::uuid[])"
)


def delete_eval_rows(dsn: str, user_id: str, prompt_version: str, decision_ids: list[str],
                     *, connect: Callable[..., Any] | None = None) -> int:
    """Delete the eval user's rows for ``prompt_version``; return the count."""
    require_loopback("DATABASE_URL", dsn)
    if not prompt_version:
        raise ValueError("prompt_version is required")
    uuid.UUID(user_id)  # ValueError on anything that is not one user id
    if not decision_ids:
        raise ValueError("decision_ids is required")
    ids = [str(uuid.UUID(d)) for d in decision_ids]
    if connect is None:
        import psycopg

        connect = psycopg.connect
    with connect(dsn, connect_timeout=5) as conn:
        with conn.cursor() as cur:
            cur.execute(DELETE_SQL, (user_id, prompt_version, ids))
            count = cur.rowcount
        conn.commit()
    return int(count)
