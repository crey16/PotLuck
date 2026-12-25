"""Coach HTTP routes (#54 status, #58 explain). Mounted in ``api/index.py``.

``GET /api/coach/status`` tells a signed-in user's browser whether to show the
coach at all. It is always 200 ``{"available": bool}``: the engine's address,
key, load and errors stay server-side, and no model name is reported because
the engine's ``/health`` does not give one. Auth runs before the probe, so an
anonymous caller cannot make the server contact the engine.

``POST /api/coach/explain`` ``{decision_id, mode}`` returns the coach's note
for one of the caller's own decisions (logic in ``api/coach/service.py``):

=====  ===========================================================
200    ``{"text", "source": "llm"|"llm_retry"|"template", "ai", "cached"}``
401    no or bad token
404    ``{"detail": "play decision not found"}``: missing or not yours
422    bad body (unknown mode, bad UUID, extra field)
503    ``{"reason": "coach_unavailable"}``: engine off, down, busy or
       too slow (or no DB connection in time). The client hides the
       note; nothing was cached.
=====  ===========================================================

Both routes send ``Cache-Control: no-store``. The explain route is sync
(``def``) so FastAPI runs its blocking engine and DB calls in the threadpool.
"""
from __future__ import annotations

from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict

from api.coach import service
from api.coach.engine import EngineClient, get_engine_client
from api.deps import current_user_id

router = APIRouter()

_NO_STORE = {"Cache-Control": "no-store"}


@router.get("/api/coach/status")
def coach_status(
    response: Response,
    _user_id: str = Depends(current_user_id),
    engine: EngineClient = Depends(get_engine_client),
) -> dict:
    response.headers["Cache-Control"] = "no-store"
    return {"available": engine.is_available()}


class ExplainIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision_id: UUID
    mode: Literal["live", "review"]


@router.post("/api/coach/explain")
def coach_explain(
    body: ExplainIn,
    request: Request,
    user_id: str = Depends(current_user_id),
    engine: EngineClient = Depends(get_engine_client),
):
    try:
        result = service.explain(
            body.decision_id, body.mode, user_id, engine,
            request_id=getattr(request.state, "request_id", None),
        )
    except service.CoachUnavailable:
        return JSONResponse(
            status_code=503, content={"reason": "coach_unavailable"}, headers=_NO_STORE
        )
    return JSONResponse(
        content={
            "text": result.text,
            "source": result.source,
            "ai": result.ai,
            "cached": result.cached,
        },
        headers=_NO_STORE,
    )
