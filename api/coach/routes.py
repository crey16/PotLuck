"""Coach HTTP routes (#54). Mounted in ``api/index.py`` by #58, which also
adds ``/api/coach/explain`` here.

``GET /api/coach/status`` tells a signed-in user's browser whether to show the
coach at all. It is always 200 ``{"available": bool}``: the engine's address,
key, load and errors stay server-side, and no model name is reported because
the engine's ``/health`` does not give one. Auth runs before the probe, so an
anonymous caller cannot make the server contact the engine.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Response

from api.coach.engine import EngineClient, get_engine_client
from api.deps import current_user_id

router = APIRouter()


@router.get("/api/coach/status")
def coach_status(
    response: Response,
    _user_id: str = Depends(current_user_id),
    engine: EngineClient = Depends(get_engine_client),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return {"available": engine.is_available()}
