"""Release metadata and deterministic archive tests."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import build_package  # noqa: E402


class ReleaseTests(unittest.TestCase):
    def test_versions_are_synchronized(self):
        version = build_package.version_of(ROOT)
        self.assertEqual(version, "1.0.0")
        pyproject = tomllib.loads(
            (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        )
        self.assertEqual(pyproject["project"]["name"], "vertex-agent-interface")
        self.assertEqual(pyproject["project"]["version"], version)
        config_text = (ROOT / "app" / "config.py").read_text(encoding="utf-8")
        match = re.search(r'VERSION\s*=\s*"([0-9.]+)"', config_text)
        self.assertIsNotNone(match)
        self.assertEqual(match.group(1), version)
        mermaid = json.loads(
            (ROOT / "servers" / "mermaid-mcp" / "package.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(mermaid["version"], version)

    def test_repository_contains_no_personal_paths_or_project_ids(self):
        text_files = [
            path
            for path in ROOT.rglob("*")
            if path.is_file()
            and ".git" not in path.parts
            and ".venv" not in path.parts
            and "node_modules" not in path.parts
            and path.suffix.lower()
            not in {".png", ".jpg", ".jpeg", ".gif", ".webp", ".zip", ".xlsx"}
        ]
        offenders = []
        for path in text_files:
            try:
                text = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            forbidden = (
                "/home/" + "murad",
                "vertex-ai-" + "1589",
                "519051" + "953951",
            )
            if any(marker in text for marker in forbidden):
                offenders.append(path.relative_to(ROOT).as_posix())
        self.assertEqual(offenders, [])

    def _build(self, out: Path):
        completed = subprocess.run(
            [
                sys.executable,
                str(ROOT / "build_package.py"),
                "--source",
                str(ROOT),
                "--out",
                str(out),
            ],
            cwd=ROOT,
            check=False,
            capture_output=True,
            text=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr + completed.stdout)

    def test_release_archive_is_deterministic_and_complete(self):
        version = build_package.version_of(ROOT)
        with tempfile.TemporaryDirectory() as first_tmp, tempfile.TemporaryDirectory() as second_tmp:
            first = Path(first_tmp)
            second = Path(second_tmp)
            self._build(first)
            self._build(second)
            name = f"vertex-agent-interface-{version}.zip"
            first_hash = hashlib.sha256((first / name).read_bytes()).hexdigest()
            second_hash = hashlib.sha256((second / name).read_bytes()).hexdigest()
            self.assertEqual(first_hash, second_hash)
            self.assertEqual(
                (first / "SHA256SUMS").read_text(encoding="utf-8"),
                f"{first_hash}  {name}\n",
            )
            with zipfile.ZipFile(first / name) as archive:
                names = set(archive.namelist())
            root = f"vertex-agent-interface-{version}"
            for required in (
                "README.md",
                "LICENSE",
                "VERSION",
                "CHANGELOG.md",
                "SECURITY.md",
                "TUTORIAL.md",
                "requirements.txt",
                "pyproject.toml",
                "start.sh",
                "verify.py",
                "build_package.py",
                ".env.example",
                ".mcp.json",
                "app/server.py",
                "app/static/index.html",
                "servers/mermaid-mcp/src/catalog.js",
                "warehouse/run_sql.py",
                "docs/install.md",
                "docs/testing.md",
                "docs/troubleshooting.md",
                "tests/test_release.py",
            ):
                self.assertIn(f"{root}/{required}", names)
            self.assertFalse(any("node_modules/" in item for item in names))
            self.assertFalse(any(".venv/" in item for item in names))
            self.assertFalse(any("reports/" in item for item in names))
            self.assertFalse(
                any("__pycache__/" in item or item.endswith(".pyc") for item in names)
            )

    def test_cli_scripts_have_help(self):
        for script in ("verify.py", "build_package.py"):
            completed = subprocess.run(
                [sys.executable, str(ROOT / script), "--help"],
                cwd=ROOT,
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertIn("usage:", completed.stdout.lower())


if __name__ == "__main__":
    unittest.main()
