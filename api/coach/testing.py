"""A fake inference engine for tests (#54; used by #58 and #61).

``FakeEngine`` is a real HTTP server on ``127.0.0.1:0`` (a free port) that
behaves like ``~/code/inference-engine``'s ``engine serve`` as described in its
``docs/server.md`` and ``src/server.cpp``:

- the API key check runs before routing, on every path (``/health`` too), and
  answers ``401 {"error":"missing or wrong API key"}``;
- ``GET /health`` returns the real shape; other methods get 405;
- ``POST /generate`` validates the body the way ``request_from_json`` does:
  unknown fields, exactly one of ``prompt``/``messages``, roles, message
  fields, ``max_tokens`` 1-1024, ``temperature`` 0-10, ``top_p`` (0, 1],
  ``seed`` >= 0, ``stop`` <= 16, ``choices`` 1-256, JSON types. A typo in a
  caller's request therefore fails in tests, not only in production;
- the body is parsed like ``src/json.cpp``: strict UTF-8, no ``NaN`` or
  ``Infinity``, numbers must fit a double ("number out of range"), duplicate
  keys and nesting deeper than 64 are rejected, all as
  ``400 {"error": "invalid JSON ..."}``;
- like ``src/http.cpp``, the query string is dropped from the path, and
  HTTP-level errors (POST/PUT without ``Content-Length`` -> 411, a bad
  ``Content-Length`` -> 400, over 1 MB -> 413, ``Transfer-Encoding`` -> 501)
  come before the key check, as ``text/plain``;
- every other response is JSON with ``Connection: close``; errors are
  ``{"error": "..."}``. Any method other than the right one gets 405 on a
  known path (HEAD, PATCH and OPTIONS included).

Scripting::

    with FakeEngine(api_key="k") as fe:
        fe.queue(FakeResponse.ok(text="Fold."), FakeResponse.error(503, "busy, try again later"))
        fe.health = FakeResponse.error(500, "boom")   # override /health
        fe.latency = 0.2                               # added to every response
        fe.stop(); fe.restart()                        # refused, then back on the same port
        fe.requests                                    # [RecordedRequest(...), ...]

An empty queue answers ``/generate`` with a default ok. A request that fails
validation is answered 400 and does not consume the queue.

This module ships inside the ``api`` package, so it does not import pytest:
each test file writes its own fixture. Production code must never import it.
Streaming (``"stream": true``) is not faked; it answers 500.
"""
from __future__ import annotations

import hmac
import json
import math
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

# Mirrors kFields in inference-engine src/server.cpp.
GENERATE_FIELDS = frozenset(
    {"prompt", "messages", "max_tokens", "temperature", "top_k", "top_p", "seed",
     "stop", "choices", "stop_at_eos", "stream"}
)
MAX_TOKENS_LIMIT = 1024
MAX_BODY_BYTES = 1 << 20
DEFAULT_HEALTH = {"status": "ok", "load": 0, "max_batch": 8, "layers": 24, "hidden_size": 2048}
FINISH_REASONS = frozenset({"length", "end_of_text", "stop_string", "cancelled", "choice"})


@dataclass(frozen=True)
class FakeResponse:
    status: int
    body: bytes
    delay: float = 0.0
    content_type: str = "application/json"

    @classmethod
    def ok(cls, text: str = " Fold.", finish_reason: str = "end_of_text", *,
           delay: float = 0.0, **fields: Any) -> FakeResponse:
        """A 200 ``/generate`` body; any field can be overridden by keyword."""
        body = {
            "text": text,
            "finish_reason": finish_reason,
            "choice": None,
            "prompt_tokens": 12,
            "generated_tokens": 3,
            "cached_tokens": 0,
            "prefill_seconds": 0.01,
            "decode_seconds": 0.02,
        }
        body.update(fields)
        return cls.json(200, body, delay=delay)

    @classmethod
    def error(cls, status: int, message: str, *, delay: float = 0.0) -> FakeResponse:
        return cls.json(status, {"error": message}, delay=delay)

    @classmethod
    def json(cls, status: int, obj: Any, *, delay: float = 0.0) -> FakeResponse:
        return cls(status, (json.dumps(obj) + "\n").encode(), delay)

    @classmethod
    def raw(cls, status: int, body: bytes, *, delay: float = 0.0,
            content_type: str = "text/plain") -> FakeResponse:
        return cls(status, body, delay, content_type)


@dataclass(frozen=True)
class RecordedRequest:
    method: str
    path: str
    headers: dict[str, str]
    json: Any = None
    body: bytes = field(default=b"", repr=False)


class _BadRequest(Exception):
    pass


# ---- JSON parsing (a port of src/json.cpp's strictness) ----------------------

MAX_JSON_DEPTH = 64


def _reject_constant(name: str) -> Any:
    raise _BadRequest(f"invalid JSON: unexpected character ({name})")


def _finite(text: str) -> float:
    d = float(text)  # float("1" + "0" * 400) is inf, not an error
    if not math.isfinite(d):
        raise _BadRequest("invalid JSON: number out of range")
    return d


def _int(text: str) -> int:
    _finite(text)
    return int(text)


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict:
    out: dict = {}
    for k, v in pairs:
        if k in out:
            raise _BadRequest("invalid JSON: duplicate key")
        out[k] = v
    return out


def _check_depth(v: Any, depth: int = 0) -> None:
    if depth > MAX_JSON_DEPTH:
        raise _BadRequest("invalid JSON: nested too deeply")
    children = v.values() if isinstance(v, dict) else v if isinstance(v, list) else ()
    for c in children:
        _check_depth(c, depth + 1)


def parse_json(body: bytes) -> Any:
    """Parse like the engine: raise ``_BadRequest("invalid JSON ...")``."""
    try:
        text = body.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _BadRequest(f"invalid JSON at byte {exc.start}: invalid UTF-8") from None
    try:
        value = json.loads(text, parse_constant=_reject_constant, parse_float=_finite,
                           parse_int=_int, object_pairs_hook=_no_duplicates)
    except json.JSONDecodeError as exc:
        raise _BadRequest(f"invalid JSON at byte {exc.pos}: {exc.msg}") from None
    except RecursionError:
        raise _BadRequest("invalid JSON: nested too deeply") from None
    _check_depth(value)
    return value


# ---- validation (a port of request_from_json) --------------------------------


def _number(v: Any, what: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise _BadRequest(f"{what} must be a number")
    return float(v)


def _whole(v: Any, what: str, lo: float, hi: float) -> int:
    d = _number(v, what)
    if d != math.floor(d) or d < lo or d > hi:
        raise _BadRequest(f"{what} must be a whole number from {int(lo)} to {int(hi)}")
    return int(d)


def _string(v: Any, what: str) -> str:
    if not isinstance(v, str):
        raise _BadRequest(f"{what} must be a string")
    return v


def _array(v: Any, what: str) -> list:
    if not isinstance(v, list):
        raise _BadRequest(f"{what} must be an array")
    return v


def _string_list(v: Any, what: str, max_items: int) -> list[str]:
    out = [_string(e, what) for e in _array(v, what)]
    if len(out) > max_items:
        raise _BadRequest(f"{what} may have at most {max_items} items")
    return out


def validate_generate(body: Any) -> None:
    """Raise ``_BadRequest`` with the engine's message if the body is invalid."""
    if not isinstance(body, dict):
        raise _BadRequest("the request body must be an object")
    for key in body:
        if key not in GENERATE_FIELDS:
            raise _BadRequest(f'unknown field "{key}"')
    if ("prompt" in body) == ("messages" in body):
        raise _BadRequest('give exactly one of "prompt" or "messages"')
    if "prompt" in body:
        if not _string(body["prompt"], "prompt"):
            raise _BadRequest("prompt must not be empty")
    else:
        messages = _array(body["messages"], "messages")
        for m in messages:
            if not isinstance(m, dict):
                raise _BadRequest("each message must be an object")
            for key in m:
                if key not in ("role", "content"):
                    raise _BadRequest(f'unknown message field "{key}"')
            if "role" not in m or "content" not in m:
                raise _BadRequest('each message needs "role" and "content"')
            if _string(m["role"], "role") not in ("system", "user", "assistant"):
                raise _BadRequest("role must be system, user or assistant")
            _string(m["content"], "content")
        if not messages:
            raise _BadRequest("messages must not be empty")
    if "max_tokens" in body:
        _whole(body["max_tokens"], "max_tokens", 1, MAX_TOKENS_LIMIT)
    if "temperature" in body:
        t = _number(body["temperature"], "temperature")
        if t < 0 or t > 10:
            raise _BadRequest("temperature must be from 0 to 10")
    if "top_k" in body:
        _whole(body["top_k"], "top_k", 0, 1e9)
    if "top_p" in body:
        p = _number(body["top_p"], "top_p")
        if not (0 < p <= 1):
            raise _BadRequest("top_p must be above 0 and at most 1")
    if "seed" in body:
        _whole(body["seed"], "seed", 0, 9007199254740991.0)
    if "stop" in body:
        _string_list(body["stop"], "stop", 16)
    if "choices" in body:
        choices = _string_list(body["choices"], "choices", 256)
        if not choices:
            raise _BadRequest("choices must not be empty")
        if any(c == "" for c in choices):
            raise _BadRequest("choices must not contain an empty string")
    for key in ("stop_at_eos", "stream"):
        if key in body and not isinstance(body[key], bool):
            raise _BadRequest(f"{key} must be true or false")


# ---- server ------------------------------------------------------------------


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    fake: FakeEngine


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: _Server

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        pass  # keep test output quiet

    def do_GET(self) -> None:  # noqa: N802
        self._handle()

    def do_POST(self) -> None:  # noqa: N802
        self._handle()

    def do_PUT(self) -> None:  # noqa: N802
        self._handle()

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle()

    def do_HEAD(self) -> None:  # noqa: N802
        self._handle()

    def do_PATCH(self) -> None:  # noqa: N802
        self._handle()

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._handle()

    def _send(self, resp: FakeResponse) -> None:
        delay = resp.delay + self.server.fake.latency
        if delay > 0:
            time.sleep(delay)
        try:
            self.send_response(resp.status)
            self.send_header("Content-Type", resp.content_type)
            self.send_header("Content-Length", str(len(resp.body)))
            self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(resp.body)
        except OSError:
            pass  # the client gave up (a timeout test); nothing to do
        self.close_connection = True

    def _handle(self) -> None:
        fake = self.server.fake
        path = self.path.split("?", 1)[0]  # http.cpp drops the query string
        body = b""
        length = self.headers.get("Content-Length")
        http_error: FakeResponse | None = None
        if self.headers.get("Transfer-Encoding") is not None:
            http_error = FakeResponse.raw(501, b"chunked request bodies are not supported\n")
        elif length is not None:
            if not length or len(length) > 12 or not length.isdigit() or not length.isascii():
                http_error = FakeResponse.raw(400, b"bad Content-Length\n")
            elif int(length) > MAX_BODY_BYTES:
                http_error = FakeResponse.raw(413, b"body too large\n")
            elif int(length) > 0:
                body = self.rfile.read(int(length))
        elif self.command in ("POST", "PUT"):
            http_error = FakeResponse.raw(411, b"Content-Length required\n")
        parsed: Any = None
        json_error: str | None = None
        try:
            parsed = parse_json(body)
        except _BadRequest as exc:
            json_error = str(exc)
        fake._record(RecordedRequest(
            method=self.command,
            path=path,
            headers={k.lower(): v for k, v in self.headers.items()},
            json=parsed,
            body=body,
        ))

        # Order as in the engine: HTTP parse errors, then the key, then routing.
        if http_error is not None:
            return self._send(http_error)
        if not fake._authorized(self.headers.get("Authorization")):
            return self._send(FakeResponse.error(401, "missing or wrong API key"))
        if path == "/health":
            if self.command != "GET":
                return self._send(FakeResponse.error(405, "use GET"))
            return self._send(fake.health or FakeResponse.json(200, DEFAULT_HEALTH))
        if path == "/generate":
            if self.command != "POST":
                return self._send(FakeResponse.error(405, "use POST"))
            try:
                if json_error is not None:
                    raise _BadRequest(json_error)
                validate_generate(parsed)
            except _BadRequest as exc:
                return self._send(FakeResponse.error(400, str(exc)))
            if parsed.get("stream"):
                return self._send(FakeResponse.error(500, "the fake engine does not stream"))
            return self._send(fake._next_generate(parsed))
        return self._send(FakeResponse.error(404, "no such endpoint"))


class FakeEngine:
    """See the module docstring. Thread-safe; one instance can serve many tests."""

    def __init__(self, api_key: str | None = None, *, host: str = "127.0.0.1") -> None:
        self._api_key = api_key
        self._host = host
        self._port = 0
        self._lock = threading.Lock()
        self._queue: deque[FakeResponse] = deque()
        self._requests: list[RecordedRequest] = []
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None
        self.health: FakeResponse | None = None
        self.latency: float = 0.0

    def __repr__(self) -> str:  # never show the key
        return f"FakeEngine(url={self.url!r})"

    # lifecycle
    def start(self) -> FakeEngine:
        if self._server is not None:
            return self
        server = _Server((self._host, self._port), _Handler)
        server.fake = self
        self._port = server.server_address[1]
        self._server = server
        self._thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05},
                                        name="fake-engine", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        """Close the listener: new connections are refused."""
        server, self._server = self._server, None
        if server is not None:
            server.shutdown()
            server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def restart(self) -> None:
        """Listen again on the same port."""
        self.stop()
        self.start()

    def __enter__(self) -> FakeEngine:
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()

    @property
    def url(self) -> str:
        return f"http://{self._host}:{self._port}"

    # scripting
    def queue(self, *responses: FakeResponse) -> None:
        with self._lock:
            self._queue.extend(responses)

    @property
    def requests(self) -> list[RecordedRequest]:
        with self._lock:
            return list(self._requests)

    def clear(self) -> None:
        """Forget recorded requests and queued responses."""
        with self._lock:
            self._requests.clear()
            self._queue.clear()

    # used by the handler
    def _record(self, req: RecordedRequest) -> None:
        with self._lock:
            self._requests.append(req)

    def _authorized(self, header: str | None) -> bool:
        if self._api_key is None:
            return True
        expected = f"Bearer {self._api_key}".encode()
        return hmac.compare_digest((header or "").encode(), expected)

    def _next_generate(self, body: dict) -> FakeResponse:
        with self._lock:
            if self._queue:
                return self._queue.popleft()
        if body.get("choices"):
            return FakeResponse.ok(text=body["choices"][0], finish_reason="choice", choice=0)
        return FakeResponse.ok()
