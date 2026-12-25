"""Client for the local inference engine that powers the coach (#54).

The coach's language model runs in a separate program, ``engine serve`` from
``~/code/inference-engine`` (its ``docs/server.md`` is the API reference). This
module is the only place PotLuck talks to it. Calls happen **server-side
only**: the browser never sees the engine's address or key.

## Configuration (read per call to ``EngineClient.from_env``)

``ENGINE_URL``
    e.g. ``http://127.0.0.1:8090``. Unset, empty, or not a well-formed
    ``http(s)://host[:port]`` (bad port, whitespace, a DNS label over 63
    characters, non-ASCII host, junk IPv6, credentials in the URL...) means
    "not configured": the coach is hidden and no socket is ever opened.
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
answer at the end, but the timeout is a hard total deadline anyway: every send
and every recv (status line, headers, body) is given only the time left, so a
proxy or server trickling bytes cannot stretch a call. (DNS lookup is not
covered; use an IP in ``ENGINE_URL`` when that matters.) A successful
``generate`` refreshes "healthy"; an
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
import io
import ipaddress
import json
import logging
import os
import re
import socket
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


_LABEL = re.compile(r"[a-z0-9_](?:[a-z0-9_-]{0,61}[a-z0-9_])?\Z")  # "_": Docker names


def _valid_host(host: str, bracketed: bool) -> bool:
    """True for an IP literal or an ASCII DNS name that ``http.client`` and
    ``socket`` will accept without raising anything but ``OSError``."""
    if bracketed:
        if "%" in host:
            return False  # zone ids ("%eth0"): not worth supporting
        try:
            return isinstance(ipaddress.ip_address(host), ipaddress.IPv6Address)
        except ValueError:
            return False
    try:
        ipaddress.IPv4Address(host)
        return True
    except ValueError:
        pass
    name = host[:-1] if host.endswith(".") else host
    if not name or len(name) > 253:
        return False
    return all(_LABEL.match(label) for label in name.split("."))


def _parse_url(url: str | None) -> _Target | None:
    """Validate ``ENGINE_URL`` once. Anything odd means "not configured", so
    no later call can trip over it (``http.client.InvalidURL``, idna's
    ``UnicodeError`` and so on)."""
    if not url or not url.strip():
        return None
    url = url.strip()
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in url):
        return None  # urlsplit silently deletes tabs/newlines; refuse instead
    try:
        parts = urlsplit(url)
        port = parts.port
        host = parts.hostname
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not host:
        return None
    if parts.username is not None or parts.password is not None:
        return None  # credentials belong in ENGINE_API_KEY, not the URL
    if port == 0:
        return None
    bracketed = "[" in parts.netloc
    if not _valid_host(host, bracketed):
        return None
    https = parts.scheme == "https"
    return _Target(https, host, port)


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


class _DeadlineRaw(io.RawIOBase):
    """Unbuffered reader that gives each recv only the time left until
    ``deadline``. ``http.client`` wraps it in a ``BufferedReader``, which may
    call ``readinto`` many times for one ``readline``; each call re-arms the
    socket timeout with what is left, so the total wait is bounded."""

    def __init__(self, sock: socket.socket, deadline: float) -> None:
        super().__init__()
        self._sock = sock
        self._raw = sock.makefile("rb", buffering=0)  # holds a ref: survives conn.close()
        self._deadline = deadline

    def readable(self) -> bool:
        return True

    def readinto(self, b: Any) -> int:
        self._sock.settimeout(_remaining(self._deadline))
        return self._raw.readinto(b)

    def close(self) -> None:
        try:
            self._raw.close()
        finally:
            super().close()


class _DeadlineSocket:
    """Stands in for ``conn.sock``: every send and every file made from it
    is bounded by the same monotonic deadline."""

    def __init__(self, sock: socket.socket, deadline: float) -> None:
        self._sock = sock
        self._deadline = deadline

    def sendall(self, data: Any) -> None:
        self._sock.settimeout(_remaining(self._deadline))
        self._sock.sendall(data)

    def makefile(self, mode: str = "rb", *args: Any, **kwargs: Any) -> io.BufferedReader:
        assert mode == "rb"
        return io.BufferedReader(_DeadlineRaw(self._sock, self._deadline))

    def close(self) -> None:
        self._sock.close()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._sock, name)


def _remaining(deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("deadline passed")
    return left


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
        host = f"[{t.host}]" if ":" in t.host else t.host
        return f"EngineClient(url='{scheme}://{host}{port}')"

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
        try:
            body: dict[str, Any] = {
                "messages": [{"role": m["role"], "content": m["content"]} for m in messages],
                "max_tokens": max_tokens,
                "temperature": temperature,
                "seed": seed,
            }
            if stop is not None:
                body["stop"] = list(stop)
            body["stream"] = False
            # allow_nan=False: the engine's parser rejects NaN/Infinity (400),
            # so fail here without a round trip.
            payload = json.dumps(body, allow_nan=False).encode()
        except (KeyError, TypeError, ValueError) as exc:
            raise EngineError(None, f"bad generate request: {type(exc).__name__}") from None

        start = time.perf_counter()
        try:
            resp = self._request("POST", "/generate", payload, timeout)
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
        transport problems, 5xx and the deadline, and nothing but
        EngineFailure for anything at all. Never puts headers in a message.

        ``timeout`` is a hard total deadline: every send and every underlying
        recv (status line, headers and body) gets only the time that is left,
        so a server trickling bytes cannot stretch the call.
        """
        t = self._target
        assert t is not None
        deadline = time.monotonic() + timeout
        headers = {"Accept": "application/json", "Connection": "close"}
        if self.__key:
            headers["Authorization"] = f"Bearer {self.__key}"
        if body is not None:
            headers["Content-Type"] = "application/json"
        conn: http.client.HTTPConnection | None = None
        try:
            cls = http.client.HTTPSConnection if t.https else http.client.HTTPConnection
            port = t.port or (443 if t.https else 80)  # explicit: "::1" must not parse as port 1
            conn = cls(t.host, port, timeout=max(0.001, min(CONNECT_TIMEOUT_S, timeout)))
            conn.connect()
            conn.sock = _DeadlineSocket(conn.sock, deadline)
            conn.request(method, path, body=body, headers=headers)
            resp = conn.getresponse()
            chunks: list[bytes] = []
            size = 0
            while True:
                chunk = resp.read(_READ_CHUNK)
                if not chunk:
                    break
                size += len(chunk)
                if size > _MAX_RESPONSE_BYTES:
                    raise EngineError(resp.status, "response too large")
                chunks.append(chunk)
            status = resp.status
        except EngineFailure:
            raise
        except Exception as exc:  # noqa: BLE001 - the contract is "only EngineFailure"
            # OSError (incl. timeouts and our deadline), HTTPException, and
            # anything odd a resolver or TLS layer raises (ValueError,
            # UnicodeError). Only the type name: never headers or the key.
            raise EngineUnavailable(f"{method} {path}: {type(exc).__name__}") from None
        finally:
            if conn is not None:
                conn.close()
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
