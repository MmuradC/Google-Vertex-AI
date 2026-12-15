#!/usr/bin/env python3
"""Verify a Vertex Agent Interface checkout or release package."""

from __future__ import annotations

import argparse
import importlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent
MIN_PYTHON = (3, 10, 0)
REQUIRED_PATHS = (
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
    "app/config.py",
    "app/env.py",
    "app/specs.py",
    "app/catalog.py",
    "app/registry.py",
    "app/worker.py",
    "app/chat.py",
    "app/static/index.html",
    "app/static/app.js",
    "servers/sql-report-mcp/src/index.py",
    "servers/mermaid-mcp/src/index.js",
    "warehouse/run_sql.py",
    "tests/test_app.py",
    "tests/test_servers.py",
    "tests/test_release.py",
    "docs/install.md",
    "docs/testing.md",
    "docs/troubleshooting.md",
)
REQUIRED_IMPORTS = (
    "mcp",
    "httpx2",
    "starlette",
    "uvicorn",
    "openpyxl",
    "requests",
    "google.auth",
    "google.genai",
    "anthropic",
)


def version():
    for line in (ROOT / "VERSION").read_text(encoding="utf-8").splitlines():
        if line.startswith("package_version="):
            return line.split("=", 1)[1].strip()
    raise SystemExit("VERSION is missing a package_version line")


def main(argv):
    parser = argparse.ArgumentParser(
        description="Verify a Vertex Agent Interface checkout or release package"
    )
    parser.add_argument(
        "--require-node",
        action="store_true",
        help="fail when Node.js is missing",
    )
    args = parser.parse_args(argv)

    errors = []
    warnings = []
    print(f"Vertex Agent Interface {version()}")
    print(f"Location: {ROOT}")

    if sys.version_info < MIN_PYTHON:
        errors.append(
            f"Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+ required; "
            f"found {sys.version.split()[0]}"
        )
    else:
        print(f"[ok] Python {sys.version.split()[0]}")

    missing = [path for path in REQUIRED_PATHS if not (ROOT / path).is_file()]
    for path in missing:
        errors.append(f"missing required file: {path}")
    if not missing:
        print(f"[ok] {len(REQUIRED_PATHS)} required files are present")

    for module in REQUIRED_IMPORTS:
        try:
            importlib.import_module(module)
        except Exception as error:
            errors.append(f"cannot import {module}: {error}")
    if not any(error.startswith("cannot import") for error in errors):
        print("[ok] Python dependencies import successfully")

    try:
        json.loads((ROOT / ".mcp.json").read_text(encoding="utf-8"))
        print("[ok] .mcp.json is valid JSON")
    except Exception as error:
        errors.append(f"invalid .mcp.json: {error}")

    node = shutil.which("node")
    if node:
        js_files = [
            ROOT / "app" / "static" / "app.js",
            *sorted((ROOT / "servers" / "mermaid-mcp" / "src").glob("*.js")),
        ]
        for path in js_files:
            completed = subprocess.run(
                [node, "--check", str(path)],
                capture_output=True,
                text=True,
                check=False,
            )
            if completed.returncode != 0:
                errors.append(f"javascript syntax check failed: {path.relative_to(ROOT)}")
        if not any(error.startswith("javascript syntax") for error in errors):
            print(f"[ok] Node.js {subprocess.run([node, '--version'], capture_output=True, text=True).stdout.strip()} and JavaScript syntax")
    elif args.require_node:
        errors.append("Node.js is not available on PATH")
    else:
        warnings.append("Node.js is not available; Mermaid server tests and checks require it")

    sys.path.insert(0, str(ROOT / "app"))
    try:
        import catalog
        import config
        import specs
        from env import EnvResolver, looks_like_literal_secret

        items = catalog.builtin()
        if len(items) < 15 or len({item.id for item in items}) != len(items):
            errors.append("built-in MCP catalogue sanity check failed")
        else:
            for item in items:
                for mapping in (item.transport.env, item.transport.headers):
                    for key, value in mapping.items():
                        if looks_like_literal_secret(key, value):
                            errors.append(f"literal secret in built-in spec {item.id}")
            print(f"[ok] Built-in catalogue: {len(items)} unique servers")
        if config.VERSION != version():
            errors.append("config.VERSION does not match VERSION")
        else:
            print(f"[ok] Application version: {config.VERSION}")
        # Smoke-test spec parsing without launching any process.
        probe = specs.from_dict({"id": "probe", "transport": {"command": "python3"}})
        if probe.id != "probe":
            errors.append("spec parsing sanity check failed")
    except Exception as error:
        errors.append(f"application sanity check failed: {error}")

    for warning in warnings:
        print(f"[warn] {warning}")
    for error in errors:
        print(f"[fail] {error}", file=sys.stderr)

    if errors:
        print(
            f"verification failed: {len(errors)} error(s), {len(warnings)} warning(s)"
        )
        return 1
    print(f"verification passed with {len(warnings)} warning(s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
