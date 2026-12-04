"""Zip a copy for an external writing assistant. Does NOT delete .env or .venv on disk."""

from __future__ import annotations

import zipfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKIP_DIRS = {".venv", "venv", "env", "__pycache__", ".git", ".pytest_cache", ".idea", ".vscode"}
SKIP_FILES = {".env"}


def _keep(path: Path) -> bool:
    rel = path.relative_to(ROOT)
    if any(p in SKIP_DIRS for p in rel.parts):
        return False
    if path.name in SKIP_FILES or path.name.endswith(".pyc"):
        return False
    return True


def main() -> None:
    out = ROOT.parent / f"adaptive-assurance-paper-{date.today().isoformat()}.zip"
    n = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in ROOT.rglob("*"):
            if not p.is_file() or not _keep(p):
                continue
            zf.write(p, Path("adaptive-assurance") / p.relative_to(ROOT))
            n += 1
    print(f"wrote {out} ({n} files)")
    print("Start here: adaptive-assurance/docs/PAPER_BRIEF.md")


if __name__ == "__main__":
    main()
