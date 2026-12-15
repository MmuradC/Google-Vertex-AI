# Troubleshooting

## `GOOGLE_CLOUD_PROJECT is not set`

Export your project id before launching the cloud tools:

```bash
export GOOGLE_CLOUD_PROJECT=your-project-id
```

The app and MCP servers refuse to send BigQuery or Vertex requests without it.
`warehouse/run_sql.py` accepts `--project` as an alternative.

## `DefaultCredentialsError`

Run the interactive Google login once in your terminal:

```bash
gcloud auth application-default login
```

The app loads without credentials, but no model or BigQuery call can answer.

## Quota or permission errors

Check that `aiplatform.googleapis.com` and `bigquery.googleapis.com` are enabled
and that the signed-in account has the required IAM roles. Claude models must
also be enabled in Vertex AI Model Garden, and the region setting is separate
from `GOOGLE_CLOUD_LOCATION`:

```bash
export CLAUDE_VERTEX_REGION=global
```

## Port 8700 is already in use

Choose another local port:

```bash
CHAT_PORT=8800 ./start.sh
```

## Mermaid diagram rendering fails

Install the Mermaid server dependencies and Chromium:

```bash
cd servers/mermaid-mcp
npm install
npx --yes puppeteer browsers install chrome
```

The chat can display Mermaid source without rendering it, but saving PNGs needs
Chromium. If `MERMAID_MAX_INLINE_BYTES=0` is set, the server returns saved file
paths instead of inline images.

## A server is missing a token

The chip shows the variable name, not its value. Add the value to `.env` (read
by the app at startup) and click restart on the server card:

```bash
cp .env.example .env
chmod 600 .env
```

## A report is missing or the schema index is empty

Run the sql-report server's `build_schema_index` tool once after the warehouse
has been built. Set `GOOGLE_CLOUD_PROJECT` and, if needed, `REPORT_INDEX_DATASET`
before starting the app.

## A server fails to start

Open its card and read the captured stderr tail. Check that the launcher
(`node`, `npx`, `uvx`, `python3`, `docker`) is installed and that any referenced
directories are inside the allowed workspace.
