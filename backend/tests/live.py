"""Start/stop a REAL uvicorn process for restart, crash and latency checks."""
import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
from websockets.sync.client import connect

BACKEND = Path(__file__).resolve().parents[1]


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


class LiveServer:
    def __init__(self, data_dir: Path, port=None):
        self.data_dir, self.port, self.proc = data_dir, port or free_port(), None
        self.base = f"http://127.0.0.1:{self.port}"

    def start(self, **extra_env):
        env = {**os.environ, "APP_DATA_DIR": str(self.data_dir), "NO_AI_LOOP": "1", "PYTHONUTF8": "1", **extra_env}
        for k in ("MERGE_FAILPOINT", "EDIT_FAILPOINT"):
            if k not in extra_env:
                env.pop(k, None)
        self.proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(self.port), "--log-level", "warning"],
                                     cwd=BACKEND, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(100):
            try:
                if httpx.get(self.base + "/api/health", timeout=1).status_code == 200:
                    return self
            except Exception:
                time.sleep(0.2)
        raise RuntimeError("server did not start")

    def kill(self):
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
        if self.proc:
            self.proc.wait(timeout=10)

    def restart(self, **env):
        self.kill()
        return self.start(**env)

    def api(self, token=None):
        return httpx.Client(base_url=self.base, headers={"Authorization": f"Bearer {token}"} if token else {}, timeout=30)

    def login(self, username, password):
        with self.api() as c:
            r = c.post("/api/login", json={"username": username, "password": password})
            r.raise_for_status()
            return r.json()["token"]

    def ws(self, token, branch_id):
        w = connect(f"ws://127.0.0.1:{self.port}/ws")
        w.send(json.dumps({"type": "auth", "token": token}))
        assert json.loads(w.recv())["type"] == "auth_ok"
        w.send(json.dumps({"type": "subscribe", "branch_id": branch_id}))
        return w


def recv_type(w, t, timeout=5, **match):
    end = time.time() + timeout
    while time.time() < end:
        try:
            m = json.loads(w.recv(timeout=max(0.05, end - time.time())))
        except TimeoutError:
            break
        if m["type"] == t and all(m.get(k) == v for k, v in match.items()):
            return m
    raise AssertionError(f"no {t} message")


def copy_seed(template_dir: Path, dest: Path):
    shutil.copytree(template_dir, dest, dirs_exist_ok=True)
