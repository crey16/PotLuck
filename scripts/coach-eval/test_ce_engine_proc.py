import socket
import stat
import sys

import pytest

import engine_proc

FAKE = '''#!{python}
import json, os, sys, time
from http.server import BaseHTTPRequestHandler, HTTPServer
args = sys.argv[1:]
assert args[0] == "serve"
port = int(args[args.index("--port") + 1])
key = os.environ[args[args.index("--api-key-env") + 1]]
open(os.environ["FAKE_ARGS_LOG"], "a").write(" ".join(args) + "\\n")
time.sleep(0.3)  # not ready at once
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        ok = self.headers.get("authorization") == "Bearer " + key
        body = json.dumps({{"status": "ok", "max_batch": 8}} if ok else {{"error": "key"}}).encode()
        self.send_response(200 if ok else 401); self.end_headers(); self.wfile.write(body)
HTTPServer(("127.0.0.1", port), H).serve_forever()
'''


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture
def fake(tmp_path, monkeypatch):
    binary = tmp_path / "engine"
    binary.write_text(FAKE.format(python=sys.executable))
    binary.chmod(binary.stat().st_mode | stat.S_IEXEC)
    args_log = tmp_path / "args.log"
    monkeypatch.setenv("FAKE_ARGS_LOG", str(args_log))
    return binary, args_log


def test_start_waits_for_health_and_never_puts_the_key_in_argv(fake, tmp_path):
    binary, args_log = fake
    key = "secret-key-123"
    proc = engine_proc.EngineProcess(binary=binary, model="models/m", cwd=tmp_path, port=free_port(),
                                     key=key, log=tmp_path / "engine.log", health_timeout=10)
    try:
        proc.start()
        assert proc.health()["max_batch"] == 8
        first = proc.pid
        proc.restart()
        assert proc.pid != first
        assert proc.health()["status"] == "ok"
    finally:
        proc.stop()
    assert proc.pid is None
    logged = args_log.read_text()
    assert "serve models/m --port" in logged and "--api-key-env ENGINE_API_KEY" in logged
    assert key not in logged
    assert key not in repr(proc)


def test_refuses_to_start_when_the_port_is_taken(fake, tmp_path):
    binary, _ = fake
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen(1)
    try:
        proc = engine_proc.EngineProcess(binary=binary, model="m", cwd=tmp_path, port=s.getsockname()[1],
                                         key="k", log=tmp_path / "e.log", health_timeout=2)
        with pytest.raises(engine_proc.EngineStartError, match="in use"):
            proc.start()
    finally:
        s.close()


def test_times_out_when_the_engine_never_gets_healthy(tmp_path):
    binary = tmp_path / "engine"
    binary.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(30)\n")
    binary.chmod(0o755)
    proc = engine_proc.EngineProcess(binary=binary, model="m", cwd=tmp_path, port=free_port(),
                                     key="k", log=tmp_path / "e.log", health_timeout=1)
    with pytest.raises(engine_proc.EngineStartError, match="healthy"):
        proc.start()
    assert proc.pid is None
