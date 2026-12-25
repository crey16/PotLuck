"""Guards the Prometheus half of the observability middleware (#10).

Three things are protected. **Exposure**: `/api/metrics` must not exist unless
an operator turned it on with ``METRICS_TOKEN``, and must refuse anyone without
that token — so Vercel production, which sets no token, exposes nothing.
**Cardinality**: the route label is the matched template, never the raw path,
or one UUID per hand becomes one time series per hand. **The contract**: the
names in ``infra/metrics-contract.md`` are what dashboards (#20) and the load
test (#21) query, so a rename here must be a deliberate edit there too.
"""
from __future__ import annotations

import pathlib
import re

from fastapi import FastAPI
from fastapi.testclient import TestClient
from prometheus_client.parser import text_string_to_metric_families

from api import observability
from api.metrics import router as metrics_router

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
TOKEN = "s3cret-metrics-token"

REQUESTS = "potluck_http_requests_total"
DURATION = "potluck_http_request_duration_seconds"
IN_PROGRESS = "potluck_http_requests_in_progress"
EXCEPTIONS = "potluck_http_request_exceptions_total"


def _app() -> FastAPI:
    app = FastAPI()
    observability.install(app)

    @app.get("/api/health")
    def health() -> dict:
        return {"status": "ok"}

    @app.get("/api/play/hands/{hand_id}")
    def hand(hand_id: str) -> dict:
        return {"id": hand_id}

    @app.get("/api/boom")
    def boom() -> dict:
        raise RuntimeError("nope")

    app.include_router(metrics_router)
    return app


def _sample(name: str, labels: dict[str, str]) -> float:
    value = observability.METRICS_REGISTRY.get_sample_value(name, labels)
    return value or 0.0


def _quiet(monkeypatch) -> None:
    monkeypatch.setattr(observability, "perf_logging_enabled", lambda: False)


# ------------------------------------------------------------ access control


def test_endpoint_is_absent_when_no_token_is_configured(monkeypatch):
    _quiet(monkeypatch)
    monkeypatch.delenv("METRICS_TOKEN", raising=False)
    with TestClient(_app()) as client:
        response = client.get(
            "/api/metrics", headers={"authorization": f"Bearer {TOKEN}"}
        )
    # Indistinguishable from a route that does not exist.
    assert response.status_code == 404
    assert "potluck_" not in response.text


def test_an_empty_token_counts_as_unset(monkeypatch):
    _quiet(monkeypatch)
    monkeypatch.setenv("METRICS_TOKEN", "")
    with TestClient(_app()) as client:
        response = client.get("/api/metrics", headers={"authorization": "Bearer "})
    assert response.status_code == 404


def test_a_missing_token_is_refused(monkeypatch):
    _quiet(monkeypatch)
    monkeypatch.setenv("METRICS_TOKEN", TOKEN)
    with TestClient(_app()) as client:
        response = client.get("/api/metrics")
    assert response.status_code == 401
    assert response.headers.get("www-authenticate", "").lower().startswith("bearer")
    assert "potluck_" not in response.text


def test_a_wrong_token_is_refused(monkeypatch):
    _quiet(monkeypatch)
    monkeypatch.setenv("METRICS_TOKEN", TOKEN)
    with TestClient(_app()) as client:
        wrong = client.get("/api/metrics", headers={"authorization": "Bearer nope"})
        prefix = client.get(
            "/api/metrics", headers={"authorization": f"Bearer {TOKEN[:-1]}"}
        )
        scheme = client.get("/api/metrics", headers={"authorization": f"Basic {TOKEN}"})
    for response in (wrong, prefix, scheme):
        assert response.status_code in (401, 403)
        assert "potluck_" not in response.text


def test_the_right_token_returns_valid_exposition(monkeypatch):
    _quiet(monkeypatch)
    monkeypatch.setenv("METRICS_TOKEN", TOKEN)
    with TestClient(_app()) as client:
        client.get("/api/health")
        response = client.get(
            "/api/metrics", headers={"authorization": f"Bearer {TOKEN}"}
        )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    families = {f.name: f for f in text_string_to_metric_families(response.text)}
    # The parser strips `_total` from counter family names.
    assert families["potluck_http_requests"].type == "counter"
    assert families[DURATION].type == "histogram"
    assert families[IN_PROGRESS].type == "gauge"
    assert families["potluck_http_request_exceptions"].type == "counter"


def test_the_token_comparison_is_constant_time():
    source = (REPO_ROOT / "api" / "metrics.py").read_text()
    assert "compare_digest" in source


# ------------------------------------------------------------------ labels


def test_the_route_label_is_the_template_never_the_raw_path(monkeypatch):
    _quiet(monkeypatch)
    labels = {"method": "GET", "route": "/api/play/hands/{hand_id}", "status_class": "2xx"}
    before = _sample(REQUESTS, labels)
    with TestClient(_app()) as client:
        client.get("/api/play/hands/9f2c-4d1a-secret?token=abc")
        client.get("/api/play/hands/another-id")
    assert _sample(REQUESTS, labels) - before == 2

    exposition = observability.render_latest()[0].decode()
    assert "9f2c" not in exposition
    assert "another-id" not in exposition
    assert "token=abc" not in exposition


def test_unmatched_paths_collapse_to_one_series(monkeypatch):
    _quiet(monkeypatch)
    labels = {"method": "GET", "route": "unmatched", "status_class": "4xx"}
    before = _sample(REQUESTS, labels)
    with TestClient(_app()) as client:
        for i in range(20):
            client.get(f"/api/invented/{i}")
    assert _sample(REQUESTS, labels) - before == 20
    assert "/api/invented" not in observability.render_latest()[0].decode()


def test_an_unknown_method_does_not_mint_a_series(monkeypatch):
    _quiet(monkeypatch)
    labels = {"method": "OTHER", "route": "unmatched", "status_class": "4xx"}
    before = _sample(REQUESTS, labels)
    with TestClient(_app()) as client:
        client.request("FROBNICATE", "/api/health")
    assert "FROBNICATE" not in observability.render_latest()[0].decode()
    # The route matched by path but not method, so Starlette may or may not
    # attach it; either way the method is folded.
    after_unmatched = _sample(REQUESTS, labels)
    after_health = _sample(
        REQUESTS, {"method": "OTHER", "route": "/api/health", "status_class": "4xx"}
    )
    assert (after_unmatched - before) + after_health >= 1


def test_status_class_and_exceptions_are_recorded(monkeypatch):
    _quiet(monkeypatch)
    err = {"method": "GET", "route": "/api/boom", "status_class": "5xx"}
    exc = {"method": "GET", "route": "/api/boom", "exception": "RuntimeError"}
    before_err, before_exc = _sample(REQUESTS, err), _sample(EXCEPTIONS, exc)
    with TestClient(_app(), raise_server_exceptions=False) as client:
        client.get("/api/boom")
    assert _sample(REQUESTS, err) - before_err == 1
    assert _sample(EXCEPTIONS, exc) - before_exc == 1


def test_the_histogram_observes_each_request(monkeypatch):
    _quiet(monkeypatch)
    labels = {"method": "GET", "route": "/api/health"}
    count_before = _sample(f"{DURATION}_count", labels)
    sum_before = _sample(f"{DURATION}_sum", labels)
    inf_before = _sample(f"{DURATION}_bucket", {**labels, "le": "+Inf"})
    with TestClient(_app()) as client:
        for _ in range(3):
            client.get("/api/health")
    assert _sample(f"{DURATION}_count", labels) - count_before == 3
    assert _sample(f"{DURATION}_bucket", {**labels, "le": "+Inf"}) - inf_before == 3
    assert _sample(f"{DURATION}_sum", labels) >= sum_before


def test_in_progress_returns_to_its_baseline(monkeypatch):
    _quiet(monkeypatch)
    labels = {"method": "GET"}
    before = _sample(IN_PROGRESS, labels)
    with TestClient(_app(), raise_server_exceptions=False) as client:
        client.get("/api/health")
        client.get("/api/boom")
    assert _sample(IN_PROGRESS, labels) == before


def test_the_buckets_cover_a_cold_start():
    buckets = observability.LATENCY_BUCKETS
    assert list(buckets) == sorted(buckets)
    # Resolution inside the 300–800ms cold-start band, and headroom past
    # Vercel's 10s free-plan timeout.
    assert sum(1 for b in buckets if 0.3 <= b <= 0.8) >= 3
    assert max(buckets) >= 10


# ---------------------------------------------------------------- contract


def test_every_metric_is_named_in_the_contract():
    contract = (REPO_ROOT / "infra" / "metrics-contract.md").read_text()
    for name in (REQUESTS, DURATION, IN_PROGRESS, EXCEPTIONS):
        assert f"`{name}`" in contract, name
    for bucket in observability.LATENCY_BUCKETS:
        assert re.search(rf"\b{re.escape(repr(bucket))}\b", contract), bucket


def test_the_metrics_router_is_registered_on_the_real_app(monkeypatch):
    # Behavioural, not a scan of app.routes: FastAPI >=0.14x keeps included
    # routers as opaque _IncludedRouter entries, so the path is not listed.
    from api.index import app

    _quiet(monkeypatch)
    monkeypatch.setenv("METRICS_TOKEN", TOKEN)
    with TestClient(app) as client:
        response = client.get(
            "/api/metrics", headers={"authorization": f"Bearer {TOKEN}"}
        )
    assert response.status_code == 200
    assert REQUESTS.removesuffix("_total") in response.text


def test_a_route_inside_a_prefixed_router_keeps_its_full_template(monkeypatch):
    """Every real route lives in an included router; the label must still be
    the full template, prefix included."""
    from fastapi import APIRouter

    _quiet(monkeypatch)
    app = FastAPI()
    observability.install(app)
    sub = APIRouter(prefix="/api/sub")

    @sub.get("/things/{thing_id}")
    def thing(thing_id: str) -> dict:
        return {}

    app.include_router(sub)
    labels = {"method": "GET", "route": "/api/sub/things/{thing_id}", "status_class": "2xx"}
    before = _sample(REQUESTS, labels)
    with TestClient(app) as client:
        client.get("/api/sub/things/8d1e-uuid")
    assert _sample(REQUESTS, labels) - before == 1
