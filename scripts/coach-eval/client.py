"""HTTP client for the coach eval: local GoTrue password grant + the API.

Both base URLs must be loopback (checked in ``__init__``, before any socket
opens). The access token lives in a name-mangled attribute and never appears
in ``repr``, exceptions or output; request bodies are never put in errors.
Standard library only (``urllib``), so the eval needs nothing beyond the
API's own requirements.
"""
from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from localonly import Credentials, require_loopback

DEFAULT_TIMEOUT_S = 30.0
_MAX_DETAIL = 200


class ApiError(RuntimeError):
    def __init__(self, status: int, path: str, detail: str) -> None:
        self.status = status
        self.path = path
        self.detail = detail[:_MAX_DETAIL]
        super().__init__(f"{status} from {path}: {self.detail}")


@dataclass(frozen=True)
class CallResult:
    status: int
    body: Any
    wall_s: float


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # a redirect could leave loopback; treat it as an error


_OPENER = urllib.request.build_opener(_NoRedirect, urllib.request.ProxyHandler({}))


class ApiClient:
    def __init__(self, *, api_url: str, supabase_url: str, anon_key: str,
                 timeout: float = DEFAULT_TIMEOUT_S) -> None:
        self.api_url = require_loopback("API URL", api_url).rstrip("/")
        self.supabase_url = require_loopback("SUPABASE_URL", supabase_url).rstrip("/")
        self.__anon = anon_key
        self.__token: str | None = None
        self.timeout = timeout

    def __repr__(self) -> str:
        return f"ApiClient(api_url={self.api_url!r}, logged_in={self.__token is not None})"

    __str__ = __repr__

    def _send(self, method: str, url: str, path: str, body: Any, headers: dict[str, str]) -> tuple[int, Any]:
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("accept", "application/json")
        if data is not None:
            req.add_header("content-type", "application/json")
        for key, value in headers.items():
            req.add_header(key, value)
        try:
            with _OPENER.open(req, timeout=self.timeout) as resp:
                status, raw = resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            status, raw = exc.code, exc.read()
        try:
            parsed = json.loads(raw) if raw else None
        except ValueError:
            parsed = raw[:_MAX_DETAIL].decode("utf8", "replace")
        return status, parsed

    def login(self, creds: Credentials) -> None:
        path = "/auth/v1/token"
        status, body = self._send(
            "POST", f"{self.supabase_url}{path}?grant_type=password", path,
            {"email": creds.email, "password": creds.password},
            {"apikey": self.__anon},
        )
        token = body.get("access_token") if isinstance(body, dict) else None
        if status != 200 or not token:
            reason = body.get("error") or body.get("msg") if isinstance(body, dict) else None
            raise ApiError(status, path, f"login failed ({reason or 'no token'})")
        self.__token = token

    def user_id(self) -> str:
        """The signed-in user's id (the token's ``sub``; not verified here)."""
        if self.__token is None:
            raise RuntimeError("login() first")
        part = self.__token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        return str(claims["sub"])

    def request(self, method: str, path: str, body: Any = None,
                headers: dict[str, str] | None = None) -> tuple[int, Any, float]:
        if self.__token is None:
            raise RuntimeError("login() first")
        all_headers = {"authorization": f"Bearer {self.__token}", **(headers or {})}
        start = time.perf_counter()
        status, parsed = self._send(method, f"{self.api_url}{path}", path, body, all_headers)
        return status, parsed, time.perf_counter() - start

    def _ok(self, method: str, path: str, body: Any) -> Any:
        status, parsed, _ = self.request(method, path, body)
        if status not in (200, 201):
            detail = parsed.get("detail") if isinstance(parsed, dict) else parsed
            raise ApiError(status, path, json.dumps(detail) if not isinstance(detail, str) else detail)
        return parsed

    def post_json(self, path: str, body: Any) -> Any:
        return self._ok("POST", path, body)

    def patch_json(self, path: str, body: Any) -> Any:
        return self._ok("PATCH", path, body)

    # --- the play API (seeding) -------------------------------------------

    def create_session(self, client_session_id: str, config: dict) -> dict:
        return self.post_json("/api/play/sessions",
                              {"client_session_id": client_session_id, "config": config})

    def create_hand(self, session_id: str, client_hand_id: str, source_hand_id: str) -> dict:
        return self.post_json(f"/api/play/sessions/{session_id}/hands",
                              {"client_hand_id": client_hand_id, "source_hand_id": source_hand_id})

    def create_decision(self, hand_id: str, client_decision_id: str, node_path: str, action: str) -> dict:
        return self.post_json(f"/api/play/hands/{hand_id}/decisions", {
            "client_decision_id": client_decision_id,
            "node_path": node_path,
            "chosen_action_code": action,
        })

    def complete_hand(self, hand_id: str) -> dict:
        return self.patch_json(f"/api/play/hands/{hand_id}", {"status": "completed"})

    # --- the coach ---------------------------------------------------------

    def explain(self, decision_id: str, mode: str, request_id: str) -> CallResult:
        status, parsed, wall = self.request(
            "POST", "/api/coach/explain", {"decision_id": decision_id, "mode": mode},
            headers={"x-request-id": request_id},
        )
        return CallResult(status, parsed, wall)

    def coach_status(self) -> CallResult:
        status, parsed, wall = self.request("GET", "/api/coach/status")
        return CallResult(status, parsed, wall)
