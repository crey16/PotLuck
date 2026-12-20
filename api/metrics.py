"""Prometheus exposition at ``GET /api/metrics`` (#10).

The series themselves are recorded by the M8.8A middleware in
``api/observability.py``; this module only decides who may read them.
``infra/metrics-contract.md`` lists every name and label.

## Access

Off unless an operator turns it on. With ``METRICS_TOKEN`` unset (or empty)
the route answers 404, exactly like a path that does not exist — so Vercel,
where no token is configured, exposes nothing by default. With it set, a
scrape must send ``Authorization: Bearer <METRICS_TOKEN>``: a missing header
is 401, any other value 403. The comparison is ``hmac.compare_digest`` over
bytes so the response time does not leak how much of a guess was right.

The token is read per request rather than at import, so tests can
monkeypatch it and nothing caches a stale value.

In Kubernetes (#7) the Ingress routes ``/api`` to this service, so the path
is reachable from outside: the token is the guard. Prometheus sends it with
``authorization: {type: Bearer, credentials_file: ...}`` from a Secret. A
deny rule for ``/api/metrics`` on the Ingress is a reasonable second layer,
and then the scrape is in-cluster only.

## What it is not

On Vercel every function instance has its own in-process registry and lives
for minutes, so a scrape there samples one arbitrary instance. The numbers are
not meaningful and the endpoint stays off; the long-lived k8s pods are the
target.
"""
from __future__ import annotations

import hmac
import os

from fastapi import APIRouter, Request, Response

from api import observability

router = APIRouter()

TOKEN_ENV = "METRICS_TOKEN"


def _configured_token() -> str | None:
    token = os.environ.get(TOKEN_ENV)
    return token if token else None


def _bearer(request: Request) -> str | None:
    header = request.headers.get("authorization")
    if not header:
        return None
    scheme, _, credentials = header.partition(" ")
    if scheme.lower() != "bearer":
        return ""  # present but not a bearer token: refused as wrong, not missing
    return credentials.strip()


@router.get("/api/metrics", include_in_schema=False)
def metrics(request: Request) -> Response:
    expected = _configured_token()
    if expected is None:
        # Same body FastAPI gives an unknown path: "off" reveals nothing.
        return Response(
            content='{"detail":"Not Found"}',
            status_code=404,
            media_type="application/json",
        )

    supplied = _bearer(request)
    if supplied is None:
        return Response(
            status_code=401, headers={"WWW-Authenticate": 'Bearer realm="metrics"'}
        )
    if not hmac.compare_digest(supplied.encode(), expected.encode()):
        return Response(status_code=403)

    body, content_type = observability.render_latest()
    return Response(
        content=body,
        media_type=content_type,
        headers={"Cache-Control": "no-store"},
    )
