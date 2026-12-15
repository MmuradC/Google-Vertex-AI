# Installation

## Requirements

- Python 3.10 or newer
- Node.js 20 or newer for the Mermaid MCP server and its tests
- A Google Cloud project with the Vertex AI and BigQuery APIs enabled
- Application Default Credentials:

```bash
gcloud auth application-default login
```

## Quick start

From the repository or extracted release directory:

```bash
export GOOGLE_CLOUD_PROJECT=your-project-id
./start.sh
```

`start.sh` creates the local virtual environments, installs missing Python and
Node dependencies, and starts the interface at <http://127.0.0.1:8700>. It is
safe to re-run.

Copy `.env.example` to `.env` and set only the optional server credentials you
need:

```bash
cp .env.example .env
chmod 600 .env
```

Secrets are referenced as `${NAME}` in server specs and never sent to the
browser. The Kaggle entries use `${NAME?}` because they are optional.

## Manual environment setup

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -r requirements.txt
```

The chat app is started with:

```bash
python app/server.py
```

Its dependencies are also installed into `servers/sql-report-mcp/.venv/` by
`start.sh` so the built-in MCP servers and the chat app share one interpreter.

## Release package

```bash
unzip vertex-agent-interface-1.0.0.zip
cd vertex-agent-interface-1.0.0
export GOOGLE_CLOUD_PROJECT=your-project-id
./start.sh
```

The release archive contains the source and static frontend. Node dependencies
for the Mermaid server are installed on first run.

## Warehouse setup

The BigQuery sample warehouse SQL uses `YOUR_PROJECT_ID` as a portable
placeholder. `warehouse/run_sql.py` substitutes `GOOGLE_CLOUD_PROJECT` or
`--project` before submitting:

```bash
export GOOGLE_CLOUD_PROJECT=your-project-id
python3 warehouse/run_sql.py warehouse/01_schema.sql
python3 warehouse/run_sql.py warehouse/02_seed.sql
```

## Verification

```bash
python3 verify.py
```

Use `--require-node` in CI or release environments so a missing Node.js fails
verification.
