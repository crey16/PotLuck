"""Tests for the coach engine client, status route and fake engine (#54).

Everything runs against ``api.coach.testing.FakeEngine`` on 127.0.0.1:0, so
no real engine and no outside network is needed. Cache tests use an injected
clock instead of sleeping.
"""
from __future__ import annotations

import http.client
import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.coach import engine as engine_mod
from api.coach.engine import (
    EngineClient,
    EngineError,
    EngineFailure,
    EngineUnavailable,
    GenerateResult,
    get_engine_client,
    reset_engine_client,
)
from api.coach.routes import router
from api.coach.testing import FakeEngine, FakeResponse
from api.deps import current_user_id

KEY = "sk-test-DO-NOT-LEAK-123"


@pytest.fixture
def fake():
    with FakeEngine(api_key=KEY) as fe:
        yield fe


def _call(url: str, method: str, path: str, body=None, headers=None):
    host, port = url.removeprefix("http://").split(":")
    conn = http.client.HTTPConnection(host, int(port), timeout=5)
    data = None if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
    conn.request(method, path, body=data, headers=headers or {})
    resp = conn.getresponse()
    raw = resp.read()
    conn.close()
    return resp.status, raw, resp


def _auth() -> dict:
    return {"Authorization": f"Bearer {KEY}"}


# ---------------------------------------------------------------- fake engine


def test_fake_health_has_real_shape(fake) -> None:
    status, raw, resp = _call(fake.url, "GET", "/health", headers=_auth())
    assert status == 200
    body = json.loads(raw)
    assert set(body) == {"status", "load", "max_batch", "layers", "hidden_size"}
    assert body["status"] == "ok"
    assert resp.getheader("Connection") == "close"


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}, {"Authorization": KEY}])
@pytest.mark.parametrize("path,method", [("/health", "GET"), ("/generate", "POST")])
def test_fake_rejects_missing_or_wrong_key_on_every_path(fake, headers, path, method) -> None:
    status, raw, _ = _call(fake.url, method, path, body={"prompt": "x"}, headers=headers)
    assert status == 401
    assert json.loads(raw) == {"error": "missing or wrong API key"}


def test_fake_without_key_accepts_anyone() -> None:
    with FakeEngine() as fe:
        status, _, _ = _call(fe.url, "GET", "/health")
        assert status == 200


def test_fake_wrong_method_and_path(fake) -> None:
    assert _call(fake.url, "POST", "/health", body={}, headers=_auth())[0] == 405
    assert _call(fake.url, "GET", "/generate", headers=_auth())[0] == 405
    assert _call(fake.url, "GET", "/nope", headers=_auth())[0] == 404


@pytest.mark.parametrize(
    "body,fragment",
    [
        ({"prompt": "x", "foo": 1}, 'unknown field "foo"'),
        ({"max_tokens": 4}, 'exactly one of "prompt" or "messages"'),
        ({"prompt": "x", "messages": [{"role": "user", "content": "x"}]}, "exactly one of"),
        ({"prompt": ""}, "prompt must not be empty"),
        ({"messages": []}, "messages must not be empty"),
        ({"messages": [{"role": "tool", "content": "x"}]}, "role must be system, user or assistant"),
        ({"messages": [{"role": "user", "content": "x", "name": "a"}]}, 'unknown message field "name"'),
        ({"messages": [{"role": "user"}]}, 'needs "role" and "content"'),
        ({"prompt": "x", "max_tokens": 0}, "max_tokens"),
        ({"prompt": "x", "max_tokens": 1025}, "max_tokens"),
        ({"prompt": "x", "max_tokens": 2.5}, "max_tokens"),
        ({"prompt": "x", "temperature": 11}, "temperature"),
        ({"prompt": "x", "seed": -1}, "seed"),
        ({"prompt": "x", "stop": ["a"] * 17}, "stop"),
        ({"prompt": "x", "stream": "yes"}, "stream"),
        ({"prompt": "x", "top_p": 0}, "top_p"),
        ({"prompt": "x", "choices": []}, "choices"),
        ([1, 2], "object"),
    ],
)
def test_fake_generate_validates_like_the_real_engine(fake, body, fragment) -> None:
    status, raw, _ = _call(fake.url, "POST", "/generate", body=body, headers=_auth())
    assert status == 400
    assert fragment in json.loads(raw)["error"]


def test_fake_generate_rejects_bad_json(fake) -> None:
    status, raw, _ = _call(fake.url, "POST", "/generate", body=b"{nope", headers=_auth())
    assert status == 400
    assert "error" in json.loads(raw)


def test_fake_generate_default_ok_has_real_shape(fake) -> None:
    body = {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 8, "seed": 3, "stop": ["\n"]}
    status, raw, _ = _call(fake.url, "POST", "/generate", body=body, headers=_auth())
    assert status == 200
    out = json.loads(raw)
    assert set(out) == {
        "text", "finish_reason", "choice", "prompt_tokens", "generated_tokens",
        "cached_tokens", "prefill_seconds", "decode_seconds",
    }
    assert out["choice"] is None


def test_fake_records_requests_with_lowercase_headers(fake) -> None:
    body = {"prompt": "hello", "seed": 7}
    _call(fake.url, "POST", "/generate", body=body, headers={**_auth(), "X-Thing": "1"})
    [req] = fake.requests
    assert req.method == "POST"
    assert req.path == "/generate"
    assert req.headers["authorization"] == f"Bearer {KEY}"
    assert req.headers["x-thing"] == "1"
    assert req.json == body


def test_fake_queue_is_fifo_then_default(fake) -> None:
    fake.queue(
        FakeResponse.ok(text="first", finish_reason="stop_string"),
        FakeResponse.error(503, "busy, try again later"),
        FakeResponse.raw(200, b"not json"),
    )
    gen = lambda: _call(fake.url, "POST", "/generate", body={"prompt": "x"}, headers=_auth())  # noqa: E731
    s1, r1, _ = gen()
    assert (s1, json.loads(r1)["text"], json.loads(r1)["finish_reason"]) == (200, "first", "stop_string")
    s2, r2, _ = gen()
    assert (s2, json.loads(r2)) == (503, {"error": "busy, try again later"})
    assert gen()[:2] == (200, b"not json")
    assert gen()[0] == 200


def test_fake_invalid_request_does_not_consume_queue(fake) -> None:
    fake.queue(FakeResponse.ok(text="kept"))
    assert _call(fake.url, "POST", "/generate", body={"bad": 1}, headers=_auth())[0] == 400
    _, raw, _ = _call(fake.url, "POST", "/generate", body={"prompt": "x"}, headers=_auth())
    assert json.loads(raw)["text"] == "kept"


def test_fake_health_override(fake) -> None:
    fake.health = FakeResponse.error(500, "boom")
    status, raw, _ = _call(fake.url, "GET", "/health", headers=_auth())
    assert (status, json.loads(raw)) == (500, {"error": "boom"})


def test_fake_stop_refuses_and_restart_reuses_port(fake) -> None:
    url = fake.url
    fake.stop()
    host, port = url.removeprefix("http://").split(":")
    with pytest.raises(ConnectionRefusedError):
        socket.create_connection((host, int(port)), timeout=1).close()
    fake.restart()
    assert fake.url == url
    assert _call(fake.url, "GET", "/health", headers=_auth())[0] == 200


# ---------------------------------------------------------------- client

MSGS = [{"role": "system", "content": "You are a coach."}, {"role": "user", "content": "Why fold?"}]


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def client(fake, clock):
    return EngineClient(fake.url, KEY, clock=clock)


def _health_count(fe) -> int:
    return sum(1 for r in fe.requests if r.path == "/health")


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


# configuration


@pytest.mark.parametrize(
    "url", [None, "", "ftp://127.0.0.1:21", "127.0.0.1:8090", "http://", "http://u:pw@127.0.0.1:8090"]
)
def test_unconfigured_client_is_unavailable_without_a_socket(url, monkeypatch) -> None:
    def boom(*a, **k):
        raise AssertionError("opened a socket")

    monkeypatch.setattr(socket.socket, "connect", boom)
    c = EngineClient(url, KEY)
    assert c.is_configured() is False
    assert c.is_available() is False
    with pytest.raises(EngineUnavailable):
        c.generate(MSGS, max_tokens=8, timeout=1)


def test_https_url_counts_as_configured() -> None:
    assert EngineClient("https://engine.example.test", KEY).is_configured() is True


def test_from_env_reads_each_call(monkeypatch, fake) -> None:
    monkeypatch.delenv("ENGINE_URL", raising=False)
    monkeypatch.delenv("ENGINE_API_KEY", raising=False)
    assert EngineClient.from_env().is_configured() is False
    monkeypatch.setenv("ENGINE_URL", fake.url)
    monkeypatch.setenv("ENGINE_API_KEY", KEY)
    c = EngineClient.from_env()
    assert c.is_configured() and c.is_available()
    monkeypatch.setenv("ENGINE_URL", "")
    assert EngineClient.from_env().is_configured() is False


def test_empty_api_key_means_no_key(fake) -> None:
    with FakeEngine() as open_fe:
        assert EngineClient(open_fe.url, "").is_available() is True
        assert "authorization" not in open_fe.requests[0].headers


def test_import_makes_no_network_call() -> None:
    code = (
        "import socket\n"
        "def boom(*a, **k): raise SystemExit('network at import')\n"
        "socket.socket.connect = boom\n"
        "socket.create_connection = boom\n"
        "socket.getaddrinfo = boom\n"
        "import api.coach.engine, api.coach.routes\n"
        "print('ok')\n"
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("ENGINE_")}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env,
                         cwd=str(Path(__file__).resolve().parent.parent))
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "ok"


# healthy path


def test_is_available_probes_health_with_bearer(client, fake) -> None:
    assert client.is_available() is True
    [req] = fake.requests
    assert (req.method, req.path) == ("GET", "/health")
    assert req.headers["authorization"] == f"Bearer {KEY}"


def test_no_key_sends_no_authorization_header() -> None:
    with FakeEngine() as fe:
        assert EngineClient(fe.url, None).is_available() is True
        assert "authorization" not in fe.requests[0].headers


# health cache


def test_healthy_result_is_cached_for_15s(client, fake, clock) -> None:
    assert client.is_available() and client.is_available()
    assert _health_count(fake) == 1
    clock.now += 14.9
    assert client.is_available()
    assert _health_count(fake) == 1
    clock.now += 0.2
    assert client.is_available()
    assert _health_count(fake) == 2


def test_down_result_is_cached_for_5s_then_recovers(client, fake, clock) -> None:
    fake.stop()
    assert client.is_available() is False
    fake.restart()
    clock.now += 4.9
    assert client.is_available() is False
    assert fake.requests == []
    clock.now += 0.2
    assert client.is_available() is True
    assert _health_count(fake) == 1


def test_successful_generate_marks_healthy(client, fake, clock) -> None:
    client.generate(MSGS, max_tokens=8, timeout=2)
    assert client.is_available() is True
    assert _health_count(fake) == 0


def test_unavailable_generate_marks_down(client, fake, clock) -> None:
    assert client.is_available() is True
    fake.queue(FakeResponse.error(503, "busy, try again later"))
    with pytest.raises(EngineUnavailable):
        client.generate(MSGS, max_tokens=8, timeout=2)
    clock.now += 1
    assert client.is_available() is False
    assert _health_count(fake) == 1


def test_engine_error_from_generate_does_not_mark_down(client, fake) -> None:
    assert client.is_available() is True
    fake.queue(FakeResponse.error(400, 'unknown field "foo"'))
    with pytest.raises(EngineError):
        client.generate(MSGS, max_tokens=8, timeout=2)
    assert client.is_available() is True


def test_concurrent_status_calls_probe_once(client, fake) -> None:
    fake.latency = 0.2
    results: list[bool] = []
    threads = [threading.Thread(target=lambda: results.append(client.is_available())) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=10)  # a hung probe must fail the test, not hang the suite
    assert not any(t.is_alive() for t in threads), "a probe thread hung"
    assert results == [True] * 10
    assert _health_count(fake) == 1


# generate: success


def test_generate_sends_exact_body_and_maps_result(client, fake) -> None:
    fake.queue(FakeResponse.ok(text=" Fold: you lack equity.", finish_reason="stop_string",
                               prompt_tokens=40, generated_tokens=6, cached_tokens=30,
                               prefill_seconds=0.05, decode_seconds=0.07))
    res = client.generate(MSGS, max_tokens=60, temperature=0.3, stop=["\n\n"], seed=4, timeout=2)
    [req] = fake.requests
    assert (req.method, req.path) == ("POST", "/generate")
    assert req.headers["content-type"] == "application/json"
    assert req.headers["authorization"] == f"Bearer {KEY}"
    assert req.json == {"messages": MSGS, "max_tokens": 60, "temperature": 0.3, "seed": 4,
                        "stop": ["\n\n"], "stream": False}
    assert isinstance(res, GenerateResult)
    assert res.text == " Fold: you lack equity."
    assert res.finish_reason == "stop_string"
    assert (res.prompt_tokens, res.generated_tokens, res.cached_tokens) == (40, 6, 30)
    assert (res.prefill_seconds, res.decode_seconds) == (0.05, 0.07)
    assert res.elapsed_seconds > 0


def test_generate_without_stop_omits_the_key(client, fake) -> None:
    client.generate(MSGS, max_tokens=8, timeout=2)
    assert "stop" not in fake.requests[0].json


def test_generate_sends_only_role_and_content(client, fake) -> None:
    client.generate([{"role": "user", "content": "x", "extra": 1}], max_tokens=8, timeout=2)
    assert fake.requests[0].json["messages"] == [{"role": "user", "content": "x"}]


def test_timeout_is_keyword_only_and_required(client) -> None:
    with pytest.raises(TypeError):
        client.generate(MSGS, max_tokens=8)  # type: ignore[call-arg]


# generate: failures


def test_generate_connection_refused_is_unavailable(clock) -> None:
    c = EngineClient(f"http://127.0.0.1:{_free_port()}", KEY, clock=clock)
    with pytest.raises(EngineUnavailable):
        c.generate(MSGS, max_tokens=8, timeout=1)


def test_generate_slow_response_times_out(client, fake) -> None:
    fake.queue(FakeResponse.ok(delay=2.0))
    start = time.perf_counter()
    with pytest.raises(EngineUnavailable):
        client.generate(MSGS, max_tokens=8, timeout=0.4)
    assert time.perf_counter() - start < 0.4 + 1


def test_generate_connect_timeout_is_bounded(monkeypatch, clock) -> None:
    # 10.255.255.1 is unroutable: the connect either hangs (and our connect
    # timeout fires) or fails at once with "unreachable". Both are Unavailable.
    monkeypatch.setattr(engine_mod, "CONNECT_TIMEOUT_S", 0.2)
    c = EngineClient("http://10.255.255.1:9", KEY, clock=clock)
    start = time.perf_counter()
    with pytest.raises(EngineUnavailable):
        c.generate(MSGS, max_tokens=8, timeout=5)
    assert time.perf_counter() - start < 1.5


@pytest.mark.parametrize("status", [503, 500, 502])
def test_generate_server_errors_are_unavailable(client, fake, status) -> None:
    fake.queue(FakeResponse.error(status, "busy, try again later"))
    with pytest.raises(EngineUnavailable):
        client.generate(MSGS, max_tokens=8, timeout=2)


def test_generate_html_500_is_unavailable(client, fake) -> None:
    fake.queue(FakeResponse.raw(500, b"<html>oops</html>", content_type="text/html"))
    with pytest.raises(EngineUnavailable):
        client.generate(MSGS, max_tokens=8, timeout=2)


def test_generate_wrong_key_is_engine_error_401(fake, clock) -> None:
    c = EngineClient(fake.url, "wrong-key", clock=clock)
    with pytest.raises(EngineError) as ei:
        c.generate(MSGS, max_tokens=8, timeout=2)
    assert ei.value.status == 401
    assert ei.value.message == "missing or wrong API key"


def test_generate_400_carries_engine_message(client, fake) -> None:
    fake.queue(FakeResponse.error(400, 'unknown field "foo"'))
    with pytest.raises(EngineError) as ei:
        client.generate(MSGS, max_tokens=8, timeout=2)
    assert ei.value.status == 400
    assert ei.value.message == 'unknown field "foo"'


def test_generate_real_validation_error_surfaces(client, fake) -> None:
    with pytest.raises(EngineError) as ei:
        client.generate(MSGS, max_tokens=5000, timeout=2)
    assert ei.value.status == 400
    assert "max_tokens" in ei.value.message


def test_engine_error_message_is_truncated(client, fake) -> None:
    fake.queue(FakeResponse.error(400, "x" * 1000))
    with pytest.raises(EngineError) as ei:
        client.generate(MSGS, max_tokens=8, timeout=2)
    assert len(ei.value.message) <= 200


@pytest.mark.parametrize(
    "resp",
    [
        FakeResponse.raw(200, b"not json"),
        FakeResponse.json(200, {"finish_reason": "length"}),
        FakeResponse.json(200, ["text"]),
        FakeResponse.ok(text=None),
        FakeResponse.ok(generated_tokens="3"),
    ],
)
def test_generate_malformed_200_is_engine_error(client, fake, resp) -> None:
    fake.queue(resp)
    with pytest.raises(EngineError) as ei:
        client.generate(MSGS, max_tokens=8, timeout=2)
    assert ei.value.status == 200


def test_failures_share_a_base_class() -> None:
    assert issubclass(EngineUnavailable, EngineFailure)
    assert issubclass(EngineError, EngineFailure)


# health failure classes


def test_health_401_is_unavailable_and_warns_once(fake, clock, caplog) -> None:
    caplog.set_level(logging.WARNING, logger="api.coach.engine")
    c = EngineClient(fake.url, "wrong-key", clock=clock)
    assert c.is_available() is False
    clock.now += 6
    assert c.is_available() is False
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "API key rejected" in warnings[0].getMessage()


@pytest.mark.parametrize(
    "health",
    [
        FakeResponse.error(500, "boom"),
        FakeResponse.raw(200, b"not json"),
        FakeResponse.json(200, {"status": "starting"}),
        FakeResponse.json(200, {"status": "ok"}, delay=2.0),
    ],
)
def test_health_failures_are_unavailable(client, fake, health) -> None:
    fake.health = health
    start = time.perf_counter()
    assert client.is_available() is False
    assert time.perf_counter() - start < engine_mod.HEALTH_TIMEOUT_S + 1


def test_logs_down_and_up_transitions(client, fake, clock, caplog) -> None:
    caplog.set_level(logging.INFO, logger="api.coach.engine")
    assert client.is_available() is True
    fake.stop()
    clock.now += 16
    assert client.is_available() is False
    fake.restart()
    clock.now += 6
    assert client.is_available() is True
    msgs = [r.getMessage() for r in caplog.records if r.name == "api.coach.engine"]
    assert any("unavailable" in m for m in msgs)
    assert any("back" in m for m in msgs)


def test_api_key_never_leaks(fake, clock, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    raised: list[BaseException] = []

    wrong = EngineClient(fake.url, KEY + "-wrong", clock=clock)
    wrong.is_available()
    try:
        wrong.generate(MSGS, max_tokens=8, timeout=2)
    except EngineFailure as exc:
        raised.append(exc)

    good = EngineClient(fake.url, KEY, clock=clock)
    fake.queue(FakeResponse.ok(delay=2.0))
    try:
        good.generate(MSGS, max_tokens=8, timeout=0.3)
    except EngineFailure as exc:
        raised.append(exc)

    refused = EngineClient(f"http://127.0.0.1:{_free_port()}", KEY, clock=clock)
    refused.is_available()
    try:
        refused.generate(MSGS, max_tokens=8, timeout=1)
    except EngineFailure as exc:
        raised.append(exc)

    assert len(raised) == 3
    assert KEY not in caplog.text
    for exc in raised:
        assert KEY not in str(exc) and KEY not in repr(exc)
        assert KEY not in repr(exc.__cause__) and KEY not in str(exc.__cause__)
    for c in (wrong, good, refused):
        assert KEY not in repr(c) and KEY not in str(c)


# ---------------------------------------------------------------- status route


def _app(engine_client: EngineClient | None = None, *, signed_in: bool = True) -> TestClient:
    app = FastAPI()
    app.include_router(router)
    if signed_in:
        app.dependency_overrides[current_user_id] = lambda: "user-1"
    if engine_client is not None:
        app.dependency_overrides[get_engine_client] = lambda: engine_client
    return TestClient(app)


@pytest.fixture
def fresh_singleton():
    reset_engine_client()
    yield
    reset_engine_client()


def test_status_requires_auth_before_probing(client, fake) -> None:
    r = _app(client, signed_in=False).get("/api/coach/status")
    assert r.status_code == 401
    assert fake.requests == []


def test_status_available(client, fake) -> None:
    r = _app(client).get("/api/coach/status")
    assert r.status_code == 200
    assert r.json() == {"available": True}
    assert "model" not in r.json()
    assert r.headers["cache-control"] == "no-store"


def test_status_unconfigured() -> None:
    r = _app(EngineClient(None, None)).get("/api/coach/status")
    assert (r.status_code, r.json()) == (200, {"available": False})
    assert r.headers["cache-control"] == "no-store"


def test_status_engine_stopped(client, fake) -> None:
    fake.stop()
    r = _app(client).get("/api/coach/status")
    assert (r.status_code, r.json()) == (200, {"available": False})


def test_status_wrong_key_hides_key(fake, clock) -> None:
    secret = "sk-wrong-SECRET-456"
    r = _app(EngineClient(fake.url, secret, clock=clock)).get("/api/coach/status")
    assert (r.status_code, r.json()) == (200, {"available": False})
    assert secret not in r.text


def test_status_uses_env_singleton(fresh_singleton, monkeypatch, fake) -> None:
    monkeypatch.delenv("ENGINE_URL", raising=False)
    assert _app().get("/api/coach/status").json() == {"available": False}
    monkeypatch.setenv("ENGINE_URL", fake.url)
    monkeypatch.setenv("ENGINE_API_KEY", KEY)
    reset_engine_client()
    assert _app().get("/api/coach/status").json() == {"available": True}


def test_get_engine_client_is_a_singleton_until_reset(fresh_singleton, monkeypatch) -> None:
    monkeypatch.delenv("ENGINE_URL", raising=False)
    a = get_engine_client()
    assert get_engine_client() is a
    assert a.is_configured() is False
    monkeypatch.setenv("ENGINE_URL", "http://127.0.0.1:8090")
    assert get_engine_client() is a
    reset_engine_client()
    b = get_engine_client()
    assert b is not a and b.is_configured() is True


# ---------------------------------------------------------------- live (opt-in)


@pytest.mark.skipif(not os.environ.get("ENGINE_LIVE_URL"), reason="set ENGINE_LIVE_URL to smoke-test a real engine")
def test_live_engine_smoke() -> None:
    """Opt-in: ENGINE_LIVE_URL=http://127.0.0.1:8090 ENGINE_LIVE_KEY=... pytest -k live"""
    c = EngineClient(os.environ["ENGINE_LIVE_URL"], os.environ.get("ENGINE_LIVE_KEY"))
    assert c.is_available() is True
    res = c.generate(MSGS, max_tokens=16, seed=0, timeout=engine_mod.REVIEW_TIMEOUT_S)
    assert res.text and res.finish_reason in {"length", "end_of_text", "stop_string"}
    with pytest.raises(EngineError) as ei:
        c.generate(MSGS, max_tokens=5000, timeout=engine_mod.REVIEW_TIMEOUT_S)
    assert ei.value.status == 400


# ---------------------------------------------------------------- PR #66 debug: hard deadline

_OK_BODY = json.dumps({"text": " Fold.", "finish_reason": "end_of_text", "choice": None,
                       "prompt_tokens": 1, "generated_tokens": 1, "cached_tokens": 0,
                       "prefill_seconds": 0.0, "decode_seconds": 0.0}).encode() + b" " * 400


class TrickleServer:
    """Raw socket server: reads one request, sends ``fast`` at once, then
    trickles ``slow`` one byte every ``gap`` seconds until the client leaves."""

    def __init__(self, fast: bytes, slow: bytes, gap: float = 0.05) -> None:
        self.fast, self.slow, self.gap = fast, slow, gap
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.sock.settimeout(0.1)
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.sock.getsockname()[1]}"

    def _run(self) -> None:
        while not self.stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except OSError:
                continue
            with conn:
                conn.settimeout(2)
                buf = b""
                try:
                    while b"\r\n\r\n" not in buf:
                        chunk = conn.recv(65536)
                        if not chunk:
                            break
                        buf += chunk
                    head, _, rest = buf.partition(b"\r\n\r\n")
                    for line in head.split(b"\r\n"):
                        if line.lower().startswith(b"content-length:"):
                            need = int(line.split(b":")[1]) - len(rest)
                            while need > 0:
                                need -= len(conn.recv(65536))
                    conn.sendall(self.fast)
                    for b in self.slow:
                        if self.stop.is_set():
                            break
                        conn.sendall(bytes([b]))
                        time.sleep(self.gap)
                except OSError:
                    pass

    def close(self) -> None:
        self.stop.set()
        self.thread.join(timeout=5)
        self.sock.close()


_HEAD = (b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n"
         b"Content-Length: " + str(len(_OK_BODY)).encode() + b"\r\n")


@pytest.mark.parametrize(
    "fast,slow",
    [
        pytest.param(b"", _HEAD + b"\r\n" + _OK_BODY, id="status-line"),
        pytest.param(b"HTTP/1.1 200 OK\r\n", _HEAD.split(b"\r\n", 1)[1] + b"X-Pad: " + b"a" * 400
                     + b"\r\n\r\n" + _OK_BODY, id="headers"),
        pytest.param(_HEAD + b"\r\n", _OK_BODY, id="body"),
    ],
)
@pytest.mark.parametrize("op", ["generate", "health"])
def test_trickle_respects_total_deadline(fast, slow, op, clock, monkeypatch) -> None:
    monkeypatch.setattr(engine_mod, "HEALTH_TIMEOUT_S", 0.5)
    srv = TrickleServer(fast, slow)
    try:
        c = EngineClient(srv.url, KEY, clock=clock)
        start = time.perf_counter()
        if op == "generate":
            with pytest.raises(EngineUnavailable):
                c.generate(MSGS, max_tokens=8, timeout=0.5)
        else:
            assert c.is_available() is False
        assert time.perf_counter() - start < 0.5 + 0.3
    finally:
        srv.close()


def test_fast_full_response_still_succeeds_through_raw_server(clock) -> None:
    srv = TrickleServer(_HEAD + b"\r\n" + _OK_BODY, b"")
    try:
        res = EngineClient(srv.url, KEY, clock=clock).generate(MSGS, max_tokens=8, timeout=2)
        assert res.text == " Fold."
    finally:
        srv.close()


# ---------------------------------------------------------------- PR #66 debug: malformed URLs

BAD_URLS = [
    "http://exa mple:80",
    "http://" + "a" * 64 + ".example",
    "http://" + "a" * 250 + ".example",
    "http://127.0.0.1:99999",
    "http://127.0.0.1:0",
    "http://127.0.0.1:abc",
    "http://127.0.0.1:-1",
    "http://[::1",
    "http://[zz::1]:80",
    "http://[::1%eth0]:80",
    "http://-bad-.example",
    "http://a..b",
    "http://exa\tmple",
    "http://ex\x00ample",
    "http://exämple.test:1",
    "file:///etc/passwd",
    "javascript:alert(1)",
    "gopher://127.0.0.1:70",
    "http:///path",
    "http://:80",
    "  ",
]


@pytest.mark.parametrize("url", BAD_URLS)
def test_malformed_url_is_unconfigured_and_never_raises(url, monkeypatch) -> None:
    def boom(*a, **k):
        raise AssertionError("opened a socket")

    monkeypatch.setattr(socket.socket, "connect", boom)
    monkeypatch.setattr(socket, "getaddrinfo", boom)
    c = EngineClient(url, KEY)
    assert c.is_configured() is False
    assert c.is_available() is False
    with pytest.raises(EngineUnavailable):
        c.generate(MSGS, max_tokens=8, timeout=0.5)
    assert KEY not in repr(c)


@pytest.mark.parametrize("url", ["http://exa mple:80", "http://" + "a" * 64 + ".example"])
def test_status_endpoint_with_malformed_env_url_is_200_false(url, fresh_singleton, monkeypatch) -> None:
    monkeypatch.setenv("ENGINE_URL", url)
    monkeypatch.setenv("ENGINE_API_KEY", KEY)
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[current_user_id] = lambda: "user-1"
    r = TestClient(app, raise_server_exceptions=False).get("/api/coach/status")
    assert (r.status_code, r.json()) == (200, {"available": False})


@pytest.mark.parametrize(
    "url", ["http://localhost:8090", "http://LOCALHOST:8090/", "https://engine.example.test",
            "http://[::1]:8090", "http://10.0.0.5", "http://my-host.internal:1", "http://a.b.c.",
            "http://coach_engine:8090"]
)
def test_valid_urls_still_configured(url) -> None:
    assert EngineClient(url, KEY).is_configured() is True


def test_ipv6_default_port_is_not_parsed_from_the_address(monkeypatch) -> None:
    seen = {}

    def fake_create(addr, *a, **k):
        seen["addr"] = addr
        raise ConnectionRefusedError

    monkeypatch.setattr(socket, "create_connection", fake_create)
    c = EngineClient("http://[::1]", KEY)
    with pytest.raises(EngineUnavailable):
        c.generate(MSGS, max_tokens=8, timeout=0.5)
    assert seen["addr"] == ("::1", 80)


def test_unexpected_exception_in_transport_becomes_unavailable(fake, clock, monkeypatch) -> None:
    def weird(*a, **k):
        raise UnicodeError("label too long")

    monkeypatch.setattr(socket, "create_connection", weird)
    c = EngineClient(fake.url, KEY, clock=clock)
    assert c.is_available() is False
    with pytest.raises(EngineUnavailable):
        c.generate(MSGS, max_tokens=8, timeout=0.5)


@pytest.mark.parametrize("temp", [float("nan"), float("inf"), float("-inf")])
def test_generate_non_finite_temperature_is_engine_error_not_sent(client, fake, temp) -> None:
    with pytest.raises(EngineError):
        client.generate(MSGS, max_tokens=8, temperature=temp, timeout=1)
    assert [r for r in fake.requests if r.path == "/generate"] == []


def test_generate_bad_messages_is_engine_failure(client) -> None:
    with pytest.raises(EngineFailure):
        client.generate([{"role": "user"}], max_tokens=8, timeout=1)  # type: ignore[list-item]
    with pytest.raises(EngineFailure):
        client.generate([{"role": "user", "content": object()}], max_tokens=8, timeout=1)  # type: ignore[list-item]


# ---------------------------------------------------------------- PR #66 debug: fake matches server.cpp


@pytest.mark.parametrize(
    "raw,fragment",
    [
        (b'{"prompt": "x", "temperature": NaN}', "invalid JSON"),
        (b'{"prompt": "x", "temperature": Infinity}', "invalid JSON"),
        (b'{"prompt": "x", "temperature": -Infinity}', "invalid JSON"),
        (b'{"prompt": "x", "max_tokens": 1' + b"0" * 400 + b"}", "number out of range"),
        (b'{"prompt": "x", "temperature": 1e400}', "number out of range"),
        (b'{"prompt": "x", "prompt": "y"}', "duplicate key"),
        (b'{"messages": [{"role": "user", "role": "user", "content": "x"}]}', "duplicate key"),
        (b"{nope", "invalid JSON at byte"),
    ],
)
def test_fake_json_parser_matches_engine(fake, raw, fragment) -> None:
    status, body, _ = _call(fake.url, "POST", "/generate", body=raw, headers=_auth())
    assert status == 400
    assert fragment in json.loads(body)["error"]
    assert fake.requests[-1].path == "/generate"


def test_fake_strips_query_string(fake) -> None:
    assert _call(fake.url, "GET", "/health?x=1", headers=_auth())[0] == 200
    status, _, _ = _call(fake.url, "POST", "/generate?y=2", body={"prompt": "x"}, headers=_auth())
    assert status == 200
    assert fake.requests[-1].path == "/generate"


@pytest.mark.parametrize("method", ["HEAD", "PATCH", "OPTIONS"])
def test_fake_other_methods_get_405_on_known_paths(fake, method) -> None:
    assert _call(fake.url, method, "/health", headers=_auth())[0] == 405


def test_fake_checks_content_length_before_auth(fake) -> None:
    host, port = fake.url.removeprefix("http://").split(":")
    with socket.create_connection((host, int(port)), timeout=5) as s:
        s.sendall(b"POST /generate HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
        data = b""
        while chunk := s.recv(65536):
            data += chunk
    assert data.startswith(b"HTTP/1.1 411")
