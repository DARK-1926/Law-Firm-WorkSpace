"""Settings read from environment variables (see .env.example). No secrets in code."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv():
    """Tiny .env reader (KEY=VALUE lines). Real environment variables win. File is optional."""
    for p in (BASE_DIR / ".env", BASE_DIR.parent / ".env"):
        if p.exists():
            for line in p.read_text(encoding="utf-8-sig").splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"'))


_load_dotenv()


def data_dir() -> Path:
    d = Path(os.environ.get("APP_DATA_DIR", str(BASE_DIR / "data")))
    d.mkdir(parents=True, exist_ok=True)
    (d / "blobs").mkdir(exist_ok=True)
    return d


def db_path() -> str:
    return os.environ.get("APP_DB_PATH", str(data_dir() / "workspace.db"))


MAX_UPLOAD_BYTES = int(os.environ.get("MAX_UPLOAD_BYTES", str(10 * 1024 * 1024)))
INVITE_TTL_HOURS = int(os.environ.get("INVITE_TTL_HOURS", "72"))
SESSION_TTL_HOURS = int(os.environ.get("SESSION_TTL_HOURS", "12"))
ALLOWED_ORIGINS = os.environ.get(
    "ALLOWED_ORIGINS", "http://localhost:8000,http://127.0.0.1:8000,http://localhost:3000,http://127.0.0.1:3000"
).split(",")
