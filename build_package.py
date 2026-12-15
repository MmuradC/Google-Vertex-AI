#!/usr/bin/env python3
"""Build a deterministic Vertex Agent Interface source release archive."""

from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import sys
import zipfile

NAME = "vertex-agent-interface"
FIXED_DATE = (2026, 1, 1, 0, 0, 0)
ROOT_FILES = (
    "README.md",
    "LICENSE",
    "VERSION",
    "CHANGELOG.md",
    "SECURITY.md",
    "TUTORIAL.md",
    "requirements.txt",
    "pyproject.toml",
    ".gitignore",
    ".env.example",
    ".mcp.json",
    "start.sh",
    "verify.py",
    "build_package.py",
)
INCLUDE_DIRS = ("app", "servers", "warehouse", "examples", "docs", "tests")
EXCLUDE_PARTS = {
    ".git",
    ".github",
    ".idea",
    ".vscode",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "charts",
    "reports",
    "data",
    "uploads",
}
EXCLUDE_PREFIXES = (
    "dist/",
    "build/",
    "app/data/",
    "servers/sql-report-mcp/reports/",
    "answer.md",
    "examples/migration-assistant/answer.md",
)
EXCLUDE_SUFFIXES = (".pyc", ".pyo", ".log", ".xlsx", ".tmp")
EXCLUDE_NAMES = {".DS_Store", "Thumbs.db"}
EXECUTABLE = {"start.sh", "verify.py", "build_package.py"}


def version_of(source: Path) -> str:
    for line in (source / "VERSION").read_text(encoding="utf-8").splitlines():
        if line.startswith("package_version="):
            return line.split("=", 1)[1].strip()
    raise SystemExit("VERSION is missing a package_version line")


def excluded(relative: Path) -> bool:
    text = relative.as_posix()
    if any(part in EXCLUDE_PARTS for part in relative.parts):
        return True
    if relative.name in EXCLUDE_NAMES or relative.name.startswith(".~lock."):
        return True
    if any(text == prefix or text.startswith(prefix) for prefix in EXCLUDE_PREFIXES):
        return True
    if relative.name.endswith(EXCLUDE_SUFFIXES):
        return True
    return False


def collect(source: Path):
    files = []
    for name in ROOT_FILES:
        path = source / name
        if not path.is_file():
            raise SystemExit(f"required file is missing: {name}")
        files.append((Path(name), path))
    for directory in INCLUDE_DIRS:
        base = source / directory
        if not base.exists():
            continue
        for current, dirnames, filenames in os.walk(base, followlinks=False):
            dirnames[:] = sorted(
                name for name in dirnames if name not in EXCLUDE_PARTS
            )
            current_path = Path(current)
            for filename in sorted(filenames):
                path = current_path / filename
                relative = path.relative_to(source)
                if excluded(relative) or not path.is_file():
                    continue
                files.append((relative, path))
    files.sort(key=lambda item: item[0].as_posix())
    return files


def main(argv):
    parser = argparse.ArgumentParser(
        description="Build the Vertex Agent Interface release archive"
    )
    parser.add_argument(
        "--source", type=Path, default=Path(__file__).resolve().parent
    )
    parser.add_argument("--out", type=Path, default=Path("dist"))
    args = parser.parse_args(argv)

    source = args.source.expanduser().resolve()
    out = args.out.expanduser().resolve()
    if not (source / "app" / "server.py").is_file():
        print("! app/server.py is missing", file=sys.stderr)
        return 2

    version = version_of(source)
    files = collect(source)
    out.mkdir(parents=True, exist_ok=True)
    archive = out / f"{NAME}-{version}.zip"
    root_name = f"{NAME}-{version}"
    with zipfile.ZipFile(
        archive, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9
    ) as zf:
        for relative, path in files:
            info = zipfile.ZipInfo(
                f"{root_name}/{relative.as_posix()}", date_time=FIXED_DATE
            )
            info.compress_type = zipfile.ZIP_DEFLATED
            mode = 0o755 if relative.as_posix() in EXECUTABLE else 0o644
            info.external_attr = (mode & 0xFFFF) << 16
            info.create_system = 3
            zf.writestr(info, path.read_bytes())

    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    (out / "SHA256SUMS").write_text(f"{digest}  {archive.name}\n", encoding="utf-8")
    print(f"built {archive}")
    print(f"  {len(files)} files, {archive.stat().st_size / (1024 * 1024):.1f} MiB")
    print(f"  sha256 {digest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
