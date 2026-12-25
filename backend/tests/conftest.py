import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import clock, db, seed as seedmod  # noqa: E402

PW = seedmod.PASSWORDS


@pytest.fixture(scope="session")
def template(tmp_path_factory):
    """Seed once per test session; every test gets a fast copy (same result as running the seed command)."""
    d = tmp_path_factory.mktemp("template")
    old = {k: os.environ.get(k) for k in ("APP_DATA_DIR", "APP_DB_PATH", "APP_MASTER_KEY")}
    os.environ["APP_DATA_DIR"] = str(d)
    os.environ.pop("APP_DB_PATH", None); os.environ.pop("APP_MASTER_KEY", None)
    ids = seedmod.seed(True)
    for k, v in old.items():
        if v is None: os.environ.pop(k, None)
        else: os.environ[k] = v
    return d, ids


@pytest.fixture
def env(tmp_path, monkeypatch, template):
    import shutil
    src, ids = template
    shutil.copytree(src, tmp_path, dirs_exist_ok=True)
    monkeypatch.setenv("APP_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("APP_DB_PATH", raising=False)
    monkeypatch.delenv("APP_MASTER_KEY", raising=False)
    monkeypatch.setenv("NO_AI_LOOP", "1")
    for k in ("MERGE_FAILPOINT", "EDIT_FAILPOINT"):
        monkeypatch.delenv(k, raising=False)
    clock.reset()
    from app.main import app
    c = TestClient(app)
    return type("Env", (), {"client": c, "ids": ids, "tmp": tmp_path})


class Who:
    def __init__(self, client, username):
        r = client.post("/api/login", json={"username": username, "password": PW[username]})
        assert r.status_code == 200, r.text
        self.h = {"Authorization": "Bearer " + r.json()["token"]}
        self.id = r.json()["user"]["id"]
        self.c = client

    def get(self, url, **k): return self.c.get(url, headers=self.h, **k)
    def post(self, url, json=None, **k): return self.c.post(url, json=json, headers={**self.h, **k.pop("headers", {})}, **k)
    def put(self, url, json=None): return self.c.put(url, json=json, headers=self.h)
    def patch(self, url, json=None): return self.c.patch(url, json=json, headers=self.h)
    def delete(self, url): return self.c.delete(url, headers=self.h)


@pytest.fixture
def users(env):
    return {n: Who(env.client, n) for n in ("maya", "arjun", "nisha", "kabir", "leena")}


@pytest.fixture
def conn(env):
    c = db.connect()
    yield c
    c.close()


A, R_, B_ = "A-ACQ-001", "A-RESTRICTED-002", "B-MATTER-001"
