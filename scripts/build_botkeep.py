#!/usr/bin/env python3
"""Create a sanitized, reproducible BotKeep runtime ZIP."""
from __future__ import annotations

import argparse
import ast
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

ROOT = Path(__file__).resolve().parents[1]
INCLUDE_FILES = (
    "botkeep_main.py", "bb_engine.py", "config.json",
    "requirements.txt", "runtime.txt", "BOTKEEP.md",
)
INCLUDE_DIRS = ("blackbird", "dashboard")
EXCLUDED_PARTS = {
    ".git", ".github", "__pycache__", ".pytest_cache", ".mypy_cache",
    "tests", "test", "var", "reports", "secrets", "dist", "node_modules",
}
EXCLUDED_NAMES = {
    ".env", ".env.botkeep", ".env.botkeep.example", "angrybird.env",
    "broker_paper.json", "live_state.json",
}


def safe_path(path: Path) -> bool:
    rel = path.relative_to(ROOT)
    if any(part in EXCLUDED_PARTS for part in rel.parts):
        return False
    if path.name in EXCLUDED_NAMES or path.name.endswith((".pyc", ".pyo", ".log")):
        return False
    if path.is_symlink() or not path.is_file():
        return False
    return True


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", default="dist/blackbird-botkeep.zip")
    args = parser.parse_args()
    output = (ROOT / args.output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)

    entrypoint = ROOT / "botkeep_main.py"
    ast.parse(entrypoint.read_text(encoding="utf-8"), filename=str(entrypoint))

    files: set[Path] = set()
    for name in INCLUDE_FILES:
        candidate = ROOT / name
        if candidate.exists() and safe_path(candidate):
            files.add(candidate)
    for dirname in INCLUDE_DIRS:
        folder = ROOT / dirname
        if folder.exists():
            files.update(p for p in folder.rglob("*") if safe_path(p))

    if not any(p.name == "botkeep_main.py" for p in files):
        raise SystemExit("missing BotKeep entrypoint")
    if not any(p.name == "requirements.txt" for p in files):
        raise SystemExit("missing requirements.txt")

    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for path in sorted(files):
            archive.write(path, path.relative_to(ROOT).as_posix())

    with ZipFile(output) as archive:
        names = archive.namelist()
        forbidden = [n for n in names if any(
            part in EXCLUDED_PARTS for part in Path(n).parts
        ) or Path(n).name in EXCLUDED_NAMES]
        if forbidden:
            raise SystemExit("unsafe ZIP entries: " + ", ".join(forbidden))
        required = {"botkeep_main.py", "bb_engine.py", "requirements.txt"}
        if not required.issubset(set(names)):
            raise SystemExit("ZIP is missing required runtime files")
    print(f"Built {output} ({output.stat().st_size} bytes, {len(files)} files)")


if __name__ == "__main__":
    main()
