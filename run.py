#!/usr/bin/env python
"""One launcher for every step (works on Windows, macOS, Linux).  Usage:
    python run.py setup     create venv, install Python + Node packages, build the UI
    python run.py seed      reset the database to the starting users/cases/documents
    python run.py start     run the app at http://localhost:8000
    python run.py test      run all automated tests
    python run.py zip       build the clean submission ZIP in ./dist
"""
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BACK, FRONT = ROOT / "backend", ROOT / "frontend"
VENV_PY = BACK / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
NPM = "npm.cmd" if os.name == "nt" else "npm"


def run(cmd, cwd=None, **kw):
    print("->", " ".join(map(str, cmd)), flush=True)
    r = subprocess.run(cmd, cwd=cwd, **kw)
    if r.returncode:
        sys.exit(r.returncode)


def setup():
    if not VENV_PY.exists():
        run([sys.executable, "-m", "venv", str(BACK / ".venv")])
    run([str(VENV_PY), "-m", "pip", "install", "-r", "requirements-dev.txt"], cwd=BACK)
    run([NPM, "install", "--no-audit", "--no-fund"], cwd=FRONT)
    run([NPM, "run", "build"], cwd=FRONT, env={**os.environ, "NEXT_TELEMETRY_DISABLED": "1"})
    seed()
    print("\nSetup done. Start the app with:  python run.py start   then open http://localhost:8000")


def seed():
    run([str(VENV_PY), "-X", "utf8", "-m", "app.seed", "--reset"], cwd=BACK)


def start():
    if not (FRONT / "out" / "index.html").exists():
        print("UI is not built yet - run: python run.py setup")
    run([str(VENV_PY), "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", os.environ.get("APP_PORT", "8000"), "--no-access-log"], cwd=BACK)


def test():
    run([str(VENV_PY), "-m", "pytest", "-q"] + sys.argv[2:], cwd=BACK)


def zip_():
    run([sys.executable, str(ROOT / "scripts" / "make_zip.py")])


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    fn = {"setup": setup, "seed": seed, "start": start, "test": test, "zip": zip_}.get(cmd)
    if not fn:
        print(__doc__); sys.exit(1)
    fn()
