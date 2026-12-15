#!/usr/bin/env bash
#
# Install whatever is missing, then open the chat app.
#
#   ./start.sh
#
# Safe to re-run: every step checks before it does anything. The one thing this
# script will not do for you is sign in — `gcloud auth application-default
# login` opens a browser for consent and is yours to run.

set -euo pipefail
cd "$(dirname "$0")"

PORT="${CHAT_PORT:-8700}"

say()  { printf '\033[1;34m==>\033[0m %s\n' "$*"; }
warn() { printf '\033[1;33m !\033[0m %s\n' "$*"; }
have() { command -v "$1" >/dev/null 2>&1; }

have python3 || { echo "python3 is required"; exit 1; }
have node    || { echo "node 20+ is required — https://nodejs.org"; exit 1; }

# --- sql-report-mcp: the report pipeline, and the venv the web UI runs on ----
if [ ! -x servers/sql-report-mcp/.venv/bin/python ]; then
  say "creating servers/sql-report-mcp/.venv"
  python3 -m venv servers/sql-report-mcp/.venv
fi
if ! servers/sql-report-mcp/.venv/bin/python -c "import mcp, openpyxl, google.auth, uvicorn" 2>/dev/null; then
  say "installing sql-report-mcp dependencies"
  servers/sql-report-mcp/.venv/bin/pip install -q --upgrade pip
  servers/sql-report-mcp/.venv/bin/pip install -q -r servers/sql-report-mcp/requirements.txt uvicorn starlette
fi
# The chat app drives the models itself, so it needs both SDKs. The MCP
# servers do not, which is why these are not in that project's requirements.txt.
if ! servers/sql-report-mcp/.venv/bin/python -c "import google.genai" 2>/dev/null; then
  say "installing google-genai (Gemini on Vertex AI)"
  servers/sql-report-mcp/.venv/bin/pip install -q google-genai
fi
if ! servers/sql-report-mcp/.venv/bin/python -c "import anthropic" 2>/dev/null; then
  say "installing anthropic[vertex] (Claude on Model Garden)"
  servers/sql-report-mcp/.venv/bin/pip install -q "anthropic[vertex]"
fi

# --- migration-assistant ------------------------------------------------------
if [ ! -x examples/migration-assistant/.venv/bin/python ]; then
  say "creating examples/migration-assistant/.venv"
  python3 -m venv examples/migration-assistant/.venv
fi
if ! examples/migration-assistant/.venv/bin/python -c "import google.genai, mcp" 2>/dev/null; then
  say "installing migration-assistant dependencies"
  examples/migration-assistant/.venv/bin/pip install -q --upgrade pip
  examples/migration-assistant/.venv/bin/pip install -q -r examples/migration-assistant/requirements.txt
fi

# --- mermaid-mcp --------------------------------------------------------------
if [ ! -d servers/mermaid-mcp/node_modules ]; then
  say "installing mermaid-mcp packages"
  (cd servers/mermaid-mcp && npm install)
fi
if [ -z "${PUPPETEER_EXECUTABLE_PATH:-}" ] && ! compgen -G "$HOME/.cache/puppeteer/chrome/*/chrome-linux64/chrome" >/dev/null; then
  say "downloading headless Chromium for Mermaid"
  (cd servers/mermaid-mcp && npx --yes puppeteer browsers install chrome)
fi

# --- credentials --------------------------------------------------------------
if [ ! -f "$HOME/.config/gcloud/application_default_credentials.json" ]; then
  warn "no Google credentials yet. The app will load, but no model will answer"
  warn "and nothing will reach BigQuery until you run, in your own terminal:"
  warn ""
  warn "    gcloud auth application-default login"
  warn ""
fi

say "http://127.0.0.1:${PORT}"
exec servers/sql-report-mcp/.venv/bin/python app/server.py
