"""Client for the local inference engine that powers the coach (#54).

The coach's language model runs in a separate program, ``engine serve`` from
``~/code/inference-engine`` (its ``docs/server.md`` is the API reference). This
module is the only place PotLuck talks to it. Calls happen **server-side
only**: the browser never sees the engine's address or key.

## Configuration (read per call to ``EngineClient.from_env``)

``ENGINE_URL``
    e.g. ``http://127.0.0.1:8090``. Unset, empty, or not ``http(s)://host``
    means "not configured": the coach is hidden and no socket is ever opened.
    That is the state on Vercel today.
``ENGINE_API_KEY``
    sent as ``Authorization: Bearer <key>`` on every request (the engine checks
    it on every path, ``/health`` included). Empty means no header. The key is
    never logged, put in an exception, or shown in ``repr``.

Start the engine locally with::

    cd ~/code/inference-engine
    ENGINE_API_KEY=... ./build/engine serve models/smollm2-1.7b-instruct-q8 \\
        --port 8090 --api-key-env ENGINE_API_KEY

## Timeouts and caching

======================  =======  ==============================================
``CONNECT_TIMEOUT_S``   0.5 s    local or tunnel: fail fast
``HEALTH_TIMEOUT_S``    1.0 s    ``/health`` probe
``LIVE_TIMEOUT_S``      3.0 s    suggested ``generate`` budget during a hand
``REVIEW_TIMEOUT_S``    8.0 s    suggested budget for hand review
``HEALTHY_TTL_S``       15 s     a healthy probe is trusted this long
``DOWN_TTL_S``          5 s      a failed probe is trusted this long
======================  =======  ==============================================

``generate(timeout=...)`` is required: callers own their budget (Vercel stops a
function at 10 s, so #58 passes what is left). The engine writes its whole
answer at the end, so the timeout bounds the total wait; a monotonic deadline
also bounds a slow trickle. A successful ``generate`` refreshes "healthy"; an
``EngineUnavailable`` from ``generate`` marks the engine down, so the next
caller does not wait out another timeout.

## Errors

========================  =====================================================
``EngineFailure``         base class; catch this to degrade gracefully
``EngineUnavailable``     not configured, refused, DNS, timeout, reset, 503,
                          any other 5xx (the engine is down or busy)
``EngineError``           ``.status`` and ``.message``: any 4xx, 401 included
                          (our config is wrong, not the engine), or a 200 whose
                          body is not the documented JSON
========================  =====================================================

## Why ``http.client``

No new dependency; the engine closes every connection, so a pooled client buys
nothing; and unlike ``urllib.request`` it never reads ``HTTP(S)_PROXY`` and never
follows redirects, so the Bearer key cannot be sent anywhere but ``ENGINE_URL``.

## Later (not in #54)

Metrics, once ``infra/metrics-contract.md`` is edited:
``potluck_engine_requests_total{op="health|generate",outcome="ok|unavailable|error"}``
and ``potluck_engine_request_duration_seconds{op}`` with ``LATENCY_BUCKETS``.
"""
from __future__ import annotations

import http.client
import json
import logging
import os
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

log = logging.getLogger("api.coach.engine")

CONNECT_TIMEOUT_S = 0.5
HEALTH_TIMEOUT_S = 1.0
LIVE_TIMEOUT_S = 3.0
REVIEW_TIMEOUT_S = 8.0
HEALTHY_TTL_S = 15.0
DOWN_TTL_S = 5.0

_MAX_MESSAGE_CHARS = 200
_MAX_RESPONSE_BYTES = 1 << 20
_READ_CHUNK = 64 * 1024


class EngineFailure(Exception):
    """Base for every engine problem. Messages never contain the API key."""


class EngineUnavailable(EngineFailure):
    """The engine cannot answer right now (or is not configured)."""


class EngineError(EngineFailure):
    """The engine answered, but with an error or a malformed body."""

    def __init__(self, status: int | None, message: str) -> None:
        self.status = status
        self.message = message[:_MAX_MESSAGE_CHARS]
        super().__init__(f"engine error {status}: {self.message}")


@dataclass(frozen=True)
class GenerateResult:
    text: str
    finish_reason: str
    prompt_tokens: int
    generated_tokens: int
    cached_tokens: int
    prefill_seconds: float
    decode_seconds: float
    elapsed_seconds: float


@dataclass(frozen=True)
class _Target:
    https: bool
    host: str
    port: int | None


def _parse_url(url: str | None) -> _Target | None:
    if not url:
        return None
    try:
        parts = urlsplit(url.strip())
        port = parts.port
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    if parts.username is not None or parts.password is not None:
        return None  # credentials belong in ENGINE_API_KEY, not the URL
    return _Target(parts.scheme == "https", parts.hostname, port)


@dataclass(frozen=True)
class _Response:
    status: int
    body: bytes


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _error_message(body: bytes) -> str:
    try:
        obj = json.loads(body)
    except ValueError:
        return "non-JSON error body"
    if isinstance(obj, dict) and isinstance(obj.get("error"), str):
        return obj["error"]
    return "error body without an \"error\" field"


class EngineClient:
    """Synchronous client. Thread-safe; share one instance per process."""

    def __init__(self, url: str | None, api_key: str | None, *,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._target = _parse_url(url)
        self.__key = api_key or None  # name-mangled: harder to print by accident
        self._clock = clock
        self._lock = threading.Lock()
        self._cached: bool | None = None
        self._expires = float("-inf")
        self._state: str | None = None  # "up" | "down" | "key_rejected"

    @classmethod
    def from_env(cls) -> EngineClient:
        return cls(os.environ.get("ENGINE_URL") or None, os.environ.get("ENGINE_API_KEY") or None)

    def __repr__(self) -> str:
        t = self._target
        if t is None:
            return "EngineClient(url=None)"
        scheme = "https" if t.https else "http"
        port = f":{t.port}" if t.port else ""
        return f"EngineClient(url='{scheme}://{t.host}{port}')"

    __str__ = __repr__

    # ---- public -----------------------------------------------------------

    def is_configured(self) -> bool:
        return self._target is not None

    def is_available(self) -> bool:
        """Cached ``/health`` probe. Never raises."""
        if self._target is None:
            return False
        fresh = self._fresh()
        if fresh is not None:
            return fresh
        with self._lock:
            fresh = self._fresh()
            if fresh is not None:
                return fresh
            ok = self._probe()
            self._remember(ok)
            return ok

    def generate(self, messages: Iterable[Mapping[str, str]], *, max_tokens: int,
                 temperature: float = 0.0, stop: Sequence[str] | None = None,
                 seed: int = 0, timeout: float) -> GenerateResult:
        if self._target is None:
            raise EngineUnavailable("engine not configured")
        body: dict[str, Any] = {
            "messages": [{"role": m["role"], "content": m["content"]} for m in messages],
            "max_tokens": max_tokens,
            "temperature": temperature,
            "seed": seed,
        }
        if stop is not None:
            body["stop"] = list(stop)
        body["stream"] = False

        start = time.perf_counter()
        try:
            resp = self._request("POST", "/generate", json.dumps(body).encode(), timeout)
            result = self._parse_generate(resp, time.perf_counter() - start)
        except EngineUnavailable:
            self._remember(False)
            raise
        except EngineError as exc:
            if exc.status == 401:
                self._transition("key_rejected")
            raise
        self._remember(True)
        return result

    # ---- internals --------------------------------------------------------

    def _fresh(self) -> bool | None:
        if self._cached is not None and self._clock() < self._expires:
            return self._cached
        return None

    def _remember(self, ok: bool) -> None:
        self._cached = ok
        self._expires = self._clock() + (HEALTHY_TTL_S if ok else DOWN_TTL_S)
        if ok:
            self._transition("up")
        elif self._state != "key_rejected":
            self._transition("down")

    def _transition(self, state: str) -> None:
        prev, self._state = self._state, state
        if prev == state:
            return
        if state == "key_rejected":
            log.warning("coach engine: API key rejected (401); check ENGINE_API_KEY")
        elif state == "down":
            log.warning("coach engine: unavailable at %r", self)
        elif prev is not None:
            log.warning("coach engine: back up at %r", self)

    def _probe(self) -> bool:
        try:
            resp = self._request("GET", "/health", None, HEALTH_TIMEOUT_S)
        except EngineFailure:
            return False
        if resp.status == 401:
            self._transition("key_rejected")
            return False
        if resp.status != 200:
            return False
        try:
            obj = json.loads(resp.body)
        except ValueError:
            return False
        if isinstance(obj, dict) and obj.get("status") == "ok":
            if self._state == "key_rejected":
                self._state = None  # key fixed; let _remember log "up" quietly
            return True
        return False

    def _request(self, method: str, path: str, body: bytes | None, timeout: float) -> _Response:
        """One request on a fresh connection; raises EngineUnavailable for
        transport problems and 5xx. Never puts headers in a message."""
        t = self._target
        assert t is not None
        deadline = time.monotonic() + timeout
        cls = http.client.HTTPSConnection if t.https else http.client.HTTPConnection
        conn = cls(t.host, t.port, timeout=max(0.001, min(CONNECT_TIMEOUT_S, timeout)))
        headers = {"Accept": "application/json", "Connection": "close"}
        if self.__key:
            headers["Authorization"] = f"Bearer {self.__key}"
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            conn.connect()

            def remaining() -> float:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError("deadline passed")
                return left

            # Keep our own reference: http.client drops conn.sock once it
            # sees "Connection: close", but the response still reads from it.
            sock = conn.sock
            sock.settimeout(remaining())
            conn.request(method, path, body=body, headers=headers)
            sock.settimeout(remaining())
            resp = conn.getresponse()
            chunks: list[bytes] = []
            size = 0
            while not resp.isclosed():  # closed (and sock released) once the body is read
                sock.settimeout(remaining())
                chunk = resp.read(_READ_CHUNK)
                if not chunk:
                    break
                size += len(chunk)
                if size > _MAX_RESPONSE_BYTES:
                    raise EngineError(resp.status, "response too large")
                chunks.append(chunk)
        except EngineFailure:
            raise
        except (OSError, http.client.HTTPException) as exc:
            raise EngineUnavailable(f"{method} {path}: {type(exc).__name__}") from None
        finally:
            conn.close()
        status = resp.status
        if status >= 500:
            raise EngineUnavailable(f"{method} {path}: engine returned {status}")
        return _Response(status, b"".join(chunks))

    def _parse_generate(self, resp: _Response, elapsed: float) -> GenerateResult:
        if resp.status != 200:
            raise EngineError(resp.status, _error_message(resp.body))
        try:
            obj = json.loads(resp.body)
        except ValueError:
            raise EngineError(200, "malformed JSON in /generate response") from None
        if not isinstance(obj, dict):
            raise EngineError(200, "/generate response is not an object")
        checks = {
            "text": lambda v: isinstance(v, str),
            "finish_reason": lambda v: isinstance(v, str),
            "prompt_tokens": _is_int,
            "generated_tokens": _is_int,
            "cached_tokens": _is_int,
            "prefill_seconds": _is_num,
            "decode_seconds": _is_num,
        }
        for name, ok in checks.items():
            if name not in obj or not ok(obj[name]):
                raise EngineError(200, f"/generate response has a missing or bad {name!r}")
        return GenerateResult(
            text=obj["text"],
            finish_reason=obj["finish_reason"],
            prompt_tokens=obj["prompt_tokens"],
            generated_tokens=obj["generated_tokens"],
            cached_tokens=obj["cached_tokens"],
            prefill_seconds=float(obj["prefill_seconds"]),
            decode_seconds=float(obj["decode_seconds"]),
            elapsed_seconds=elapsed,
        )


_client: EngineClient | None = None
_client_lock = threading.Lock()


def get_engine_client() -> EngineClient:
    """Lazy process-wide client (a FastAPI dependency). No network here."""
    global _client
    if _client is None:
        with _client_lock:
            if _client is None:
                _client = EngineClient.from_env()
    return _client


def reset_engine_client() -> None:
    """Forget the shared client, e.g. after the environment changed (tests)."""
    global _client
    with _client_lock:
        _client = None
