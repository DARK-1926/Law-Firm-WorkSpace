"""Build a clean source ZIP: no node_modules, venvs, builds, caches, databases, keys, .env, git history."""
import fnmatch
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "dist"
EXCLUDE_DIRS = {"node_modules", ".venv", "venv", "__pycache__", ".pytest_cache", ".next", "out", "dist", "data", ".git", "tmp", ".mypy_cache"}
EXCLUDE_FILES = ["*.pyc", "*.db", "*.db-wal", "*.db-shm", "*.key", ".env", "*.zip", "*.log", "next-env.d.ts", "HANDWRITTEN_ANSWERS_DRAFT.md", "VIDEO_SCRIPT.md", "SUBMISSION_CHECKLIST.md", "tsconfig.tsbuildinfo", ".DS_Store"]


def keep(p: Path) -> bool:
    rel = p.relative_to(ROOT)
    if any(part in EXCLUDE_DIRS for part in rel.parts[:-1]):
        return False
    return not any(fnmatch.fnmatch(p.name, pat) for pat in EXCLUDE_FILES)


def main():
    OUT.mkdir(exist_ok=True)
    target = OUT / "workspace-prototype-source.zip"
    n = 0
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        for p in sorted(ROOT.rglob("*")):
            if p.is_file() and keep(p):
                z.write(p, Path("workspace-prototype") / p.relative_to(ROOT))
                n += 1
    print(f"Wrote {target} ({n} files, {target.stat().st_size // 1024} KB)")
    bad = [i for i in zipfile.ZipFile(target).namelist() if any(x in i for x in ("node_modules", ".venv", ".env\n", "master.key", "workspace.db"))]
    if bad:
        sys.exit("ZIP contains forbidden files: " + ", ".join(bad[:5]))


if __name__ == "__main__":
    main()
