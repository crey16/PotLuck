"""Start, restart and stop the inference engine for a measured run.

The engine repo is read-only: this only runs its already-built binary from
its directory, with the key passed in the environment (``--api-key-env``),
never on the command line. ``restart()`` gives a cold prefix cache, which
``run_eval.py --manage-engine`` uses before every pass. Output goes to a
log file under ``.local/``.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import time
import urllib.request
from pathlib import Path

ENGINE_DIR = Path.home() / "code" / "inference-engine"
BINARY = ENGINE_DIR / "build" / "engine"
MODEL = "models/smollm2-1.7b-instruct-q8"


class EngineStartError(RuntimeError):
    pass


class EngineProcess:
    def __init__(self, *, binary: Path = BINARY, model: str = MODEL, cwd: Path = ENGINE_DIR,
                 port: int = 8090, key: str, log: Path, health_timeout: float = 60.0) -> None:
        self.binary, self.model, self.cwd, self.port = Path(binary), model, Path(cwd), port
        self.__key = key
        self.log = Path(log)
        self.health_timeout = health_timeout
        self._proc: subprocess.Popen | None = None

    def __repr__(self) -> str:
        return f"EngineProcess(port={self.port}, pid={self.pid})"

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc else None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def _port_busy(self) -> bool:
        with socket.socket() as s:
            s.settimeout(0.5)
            return s.connect_ex(("127.0.0.1", self.port)) == 0

    def health(self) -> dict:
        req = urllib.request.Request(f"{self.url}/health")
        req.add_header("authorization", f"Bearer {self.__key}")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=2) as resp:
            return json.loads(resp.read())

    def start(self) -> None:
        if self._proc is not None:
            raise EngineStartError("already started")
        if self._port_busy():
            raise EngineStartError(f"port {self.port} is in use: stop the other engine first")
        self.log.parent.mkdir(parents=True, exist_ok=True)
        env = dict(os.environ, ENGINE_API_KEY=self.__key)
        with open(self.log, "a", encoding="utf8") as out:
            self._proc = subprocess.Popen(
                [str(self.binary), "serve", self.model, "--port", str(self.port),
                 "--api-key-env", "ENGINE_API_KEY"],
                cwd=self.cwd, env=env, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            )
        deadline = time.monotonic() + self.health_timeout
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                self._proc = None
                raise EngineStartError("the engine exited during start-up (see the engine log)")
            try:
                if self.health().get("status") == "ok":
                    return
            except Exception:  # noqa: BLE001 - not listening yet
                pass
            time.sleep(0.2)
        self.stop()
        raise EngineStartError(f"the engine did not become healthy in {self.health_timeout:.0f}s")

    def stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc is None:
            return
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
        deadline = time.monotonic() + 5
        while self._port_busy() and time.monotonic() < deadline:
            time.sleep(0.1)

    def restart(self) -> None:
        self.stop()
        self.start()
