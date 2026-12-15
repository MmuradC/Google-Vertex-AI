"""Paths and settings for the chat app.

Everything is an environment variable with a default that matches how the rest
of the repo is laid out, so a fresh checkout runs with nothing configured.
"""

from __future__ import annotations

import os
import pathlib

ROOT = pathlib.Path(__file__).resolve().parent.parent
VERSION = "1.0.0"

SERVERS = ROOT / "servers"
WAREHOUSE = ROOT / "warehouse"
EXAMPLES = ROOT / "examples"
SHARED = SERVERS / "_shared"

# The venv every Python MCP server in this repo runs on, and the one this app
# itself runs on. Never resolve() it: .venv/bin/python is a symlink to the
# system interpreter, and following it loses the virtualenv.
VENV_PY = SERVERS / "sql-report-mcp" / ".venv" / "bin" / "python"

DATA = pathlib.Path(os.environ.get("CHAT_DATA_DIR", str(ROOT / "app" / "data")))
SERVERS_FILE = DATA / "servers.json"
CONVERSATIONS = DATA / "conversations"

# The directory tools write into, and the only one files are served from. Kept
# out of the repo tree on purpose.
WORKSPACE = pathlib.Path(os.environ.get("CHAT_WORKSPACE", str(DATA / "workspace"))).resolve()
REPORTS = WORKSPACE / "reports"
CHARTS = WORKSPACE / "charts"

# The root handed to the built-in filesystem server. It defaults to the whole
# home directory, which means that server can read and write anything you own —
# including `~/.ssh`, `~/.config/gcloud` and this repo's `.env`. Narrow it with
# CHAT_FS_ROOT if you want the old workspace-only behaviour:
#
#     CHAT_FS_ROOT="$PWD/app/data/workspace" ./start.sh
#
# This is the built-in spec only. The guard in `specs._validate_paths()` still
# holds every *user-added* server to the workspace.
FS_ROOT = pathlib.Path(os.environ.get("CHAT_FS_ROOT", str(pathlib.Path.home()))).resolve()

# The repository the git server opens. It cannot be WORKSPACE: `mcp-server-git`
# calls `Repo(path)` without `search_parent_directories`, so it needs a `.git`
# directly in the directory it is given, and the workspace only inherits one
# from this repo further up. Defaults to the checkout itself.
GIT_REPO = pathlib.Path(os.environ.get("CHAT_GIT_REPO", str(ROOT))).resolve()

# Where the GitHub server is allowed to clone. Its own guard resolves every
# destination and refuses anything that lands outside this.
CLONE_ROOT = pathlib.Path(
    os.environ.get("GIT_CLONE_ROOT", str(pathlib.Path.home() / "Downloads"))
).expanduser().resolve()

# Where the Kaggle server may write. Same shape as CLONE_ROOT and the same
# guard: every destination is resolved and checked against it.
KAGGLE_ROOT = pathlib.Path(
    os.environ.get("KAGGLE_DOWNLOAD_ROOT", str(pathlib.Path.home() / "Downloads"))
).expanduser().resolve()

ENV_FILE = pathlib.Path(os.environ.get("CHAT_ENV_FILE", str(ROOT / ".env")))

HOST = os.environ.get("CHAT_HOST", "127.0.0.1")
PORT = int(os.environ.get("CHAT_PORT", "8700"))

# TrustedHostMiddleware compares the Host header with its port stripped.
ALLOWED_HOSTS = sorted(
    {
        host.strip().split(":")[0]
        for host in os.environ.get("CHAT_ALLOWED_HOSTS", "127.0.0.1,localhost").split(",")
        if host.strip()
    }
)

PROJECT = os.environ.get("GOOGLE_CLOUD_PROJECT", "").strip()
LOCATION = os.environ.get("GOOGLE_CLOUD_LOCATION", "us-central1")

GEMINI_MODEL = os.environ.get("VERTEX_MODEL", "gemini-2.5-flash")

# Claude on Vertex is not served from every region, and us-central1 is not a
# safe assumption — so it is a separate setting rather than GOOGLE_CLOUD_LOCATION.
CLAUDE_REGION = os.environ.get("CLAUDE_VERTEX_REGION", "global")
CLAUDE_MODEL = os.environ.get("CLAUDE_MODEL", "claude-sonnet-5")

# How long a single tool call may take before the worker gives up. Long enough
# for a BigQuery job or a first Chromium launch.
TOOL_TIMEOUT = float(os.environ.get("CHAT_TOOL_TIMEOUT", "900"))

# Tool results go back into the model's context every turn.
MAX_TOOL_CHARS = int(os.environ.get("CHAT_MAX_TOOL_CHARS", "8000"))
MAX_TURNS = int(os.environ.get("CHAT_MAX_TURNS", "24"))

# A ceiling on how many MCP servers may be running at once. Reaching it evicts
# whatever has been idle longest rather than refusing to start anything new.
MAX_RUNNING = int(os.environ.get("CHAT_MAX_RUNNING", "12"))

# How long a worker may sit unused before it is stopped. It restarts on the next
# call, so this costs a process launch and saves one held open indefinitely.
IDLE_TIMEOUT = float(os.environ.get("CHAT_IDLE_TIMEOUT", "600"))
REAP_EVERY = float(os.environ.get("CHAT_REAP_EVERY", "60"))


def ensure_dirs() -> None:
    for path in (DATA, CONVERSATIONS, WORKSPACE, REPORTS, CHARTS):
        path.mkdir(parents=True, exist_ok=True)
