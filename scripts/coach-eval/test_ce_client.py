import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

import client as client_mod
from client import ApiClient, ApiError
from localonly import Credentials, LocalOnlyError

PASSWORD = "pw-very-secret-123"
TOKEN = "eyJhbGciOiJFUzI1NiJ9.eyJzdWIiOiJ4In0.c2lnbmF0dXJl"


class Stub:
    def __init__(self):
        self.requests = []
        self.routes = {}

    def start(self):
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def _handle(self):
                length = int(self.headers.get("content-length") or 0)
                body = self.rfile.read(length) if length else b""
                stub.requests.append(
                    {"method": self.command, "path": self.path, "headers": {k.lower(): v for k, v in self.headers.items()},
                     "json": json.loads(body) if body else None}
                )
                status, payload = stub.routes.get((self.command, self.path.split("?")[0]),
                                                  (404, {"detail": "nope"}))
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PATCH = _handle

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        return self

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def stub():
    s = Stub().start()
    s.routes[("POST", "/auth/v1/token")] = (200, {"access_token": TOKEN, "token_type": "bearer"})
    yield s
    s.stop()


def _client(stub):
    return ApiClient(api_url=stub.url, supabase_url=stub.url, anon_key="anon-key")


def test_password_grant_and_bearer(stub, capsys):
    stub.routes[("GET", "/api/coach/status")] = (200, {"available": True})
    c = _client(stub)
    c.login(Credentials("p2@example.test", PASSWORD))
    status, body, _wall = c.request("GET", "/api/coach/status", headers={"x-request-id": "ce-abcdefgh"})
    assert (status, body) == (200, {"available": True})
    auth = stub.requests[0]
    assert auth["path"] == "/auth/v1/token?grant_type=password"
    assert auth["json"] == {"email": "p2@example.test", "password": PASSWORD}
    assert auth["headers"]["apikey"] == "anon-key"
    call = stub.requests[1]
    assert call["headers"]["authorization"] == f"Bearer {TOKEN}"
    assert call["headers"]["x-request-id"] == "ce-abcdefgh"
    out = capsys.readouterr()
    for secret in (PASSWORD, TOKEN):
        assert secret not in out.out + out.err
        assert secret not in repr(c) and secret not in str(c)


def test_errors_never_carry_secrets(stub):
    stub.routes[("POST", "/api/play/sessions")] = (409, {"detail": "conflict"})
    c = _client(stub)
    c.login(Credentials("p2@example.test", PASSWORD))
    with pytest.raises(ApiError) as info:
        c.post_json("/api/play/sessions", {"a": 1})
    assert info.value.status == 409
    text = str(info.value) + repr(info.value)
    assert TOKEN not in text and PASSWORD not in text
    assert "conflict" in text


def test_failed_login_does_not_echo_the_password(stub):
    stub.routes[("POST", "/auth/v1/token")] = (400, {"error": "invalid_grant"})
    c = _client(stub)
    with pytest.raises(ApiError) as info:
        c.login(Credentials("p2@example.test", PASSWORD))
    assert PASSWORD not in str(info.value)


def test_request_without_login_is_refused(stub):
    with pytest.raises(RuntimeError):
        _client(stub).request("GET", "/api/coach/status")


def test_non_loopback_is_refused_before_any_socket(monkeypatch):
    def boom(*args, **kwargs):
        raise AssertionError("a socket was opened")

    monkeypatch.setattr(socket, "create_connection", boom)
    monkeypatch.setattr(socket.socket, "connect", boom)
    with pytest.raises(LocalOnlyError):
        ApiClient(api_url="https://example.com", supabase_url="http://127.0.0.1:1", anon_key="a")
    with pytest.raises(LocalOnlyError):
        ApiClient(api_url="http://127.0.0.1:1", supabase_url="https://abcdefghijklmnopqrst.supabase.co",
                  anon_key="a")


def test_explain_returns_status_body_and_wall_time(stub):
    stub.routes[("POST", "/api/coach/explain")] = (503, {"reason": "coach_unavailable"})
    c = _client(stub)
    c.login(Credentials("p2@example.test", PASSWORD))
    result = c.explain("00000000-0000-0000-0000-000000000001", "live", "ce-12345678-x")
    assert result.status == 503
    assert result.body == {"reason": "coach_unavailable"}
    assert result.wall_s >= 0
    sent = stub.requests[-1]
    assert sent["json"] == {"decision_id": "00000000-0000-0000-0000-000000000001", "mode": "live"}
    assert sent["headers"]["x-request-id"] == "ce-12345678-x"


def test_module_has_no_print_of_token():
    source = open(client_mod.__file__, encoding="utf8").read()
    assert "print(" not in source


def test_user_id_comes_from_the_token_subject(stub):
    import base64

    payload = base64.urlsafe_b64encode(json.dumps({"sub": "11111111-2222-3333-4444-555555555555"}).encode())
    token = "eyJhbGciOiJFUzI1NiJ9." + payload.decode().rstrip("=") + ".sig"
    stub.routes[("POST", "/auth/v1/token")] = (200, {"access_token": token})
    c = _client(stub)
    c.login(Credentials("p2@example.test", PASSWORD))
    assert c.user_id() == "11111111-2222-3333-4444-555555555555"
