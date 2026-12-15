# Vertex AI + MCP: legacy SQL migration assistant

A working sample where **Gemini on Vertex AI** drives **three MCP servers** to migrate a
Teradata query to BigQuery and diagram the result:

| Server | Kind | Used for |
| --- | --- | --- |
| `bigquerymigration.googleapis.com` | Google-managed, remote | Translating Teradata SQL to GoogleSQL |
| `bigquerydatatransfer.googleapis.com` | Google-managed, remote | Inspecting scheduled ingestion (available to the model) |
| `../../servers/mermaid-mcp` | Local, stdio | Rendering the resulting data flow to PNG |

The managed servers need no hosting — they are HTTP endpoints authenticated with your
own Google credentials and IAM roles. 32 tools reach the model in total.

## Run it

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
```

```bash
.venv/bin/python assistant.py
```

Two sample queries ship in `sql/`: `legacy_report.sql` (revenue by region) and
`5g_network_kpi.sql` (5G RAN performance by cell and network slice). Pass a path to
migrate a different file, and `--dialect` if it isn't Teradata:

```bash
.venv/bin/python assistant.py sql/5g_network_kpi.sql
.venv/bin/python assistant.py /path/to/query.sql --dialect Snowflake
```

Needs `gcloud auth application-default login`, the `aiplatform`, `bigquerymigration` and
`bigquerydatatransfer` APIs enabled, and the Mermaid server's `npm install` already done.
Set `GOOGLE_CLOUD_PROJECT` and `GOOGLE_CLOUD_PROJECT_NUMBER` before running.
`GOOGLE_CLOUD_LOCATION` and `VERTEX_MODEL` are also configurable by environment variable.

Output goes to `answer.md` (translated SQL, per-construct explanation, chart path) and
the PNG to `charts/`.

## What a run looks like

```
  [1] translate_query(...)          -> translation RUNNING
  [2] get_translation(...)          -> RUNNING
  [3] get_translation(...)          (same call again — waiting 1s)
  ...
  [6] get_translation(...)          -> SUCCEEDED, translatedQuery
  [7] visualize(...)                -> flowchart syntax
  [8] visualize(code=...)           -> charts/nightly_revenue_report_data_flow.png
```

## Things this sample had to work around

Each of these cost a debugging cycle and is worth knowing before you build your own.

**The SDK's built-in MCP support doesn't work with a live session.** The documented path
is `config.tools=[session]`, but `generate_content` runs `config.model_copy(deep=True)`
and an MCP `ClientSession` holds asyncio tasks that cannot be pickled — it fails on both
mcp 1.29 and 2.0. This is the same class of failure that breaks ADK's `McpToolset` when
deploying to Agent Engine. So the tool loop here is explicit: MCP schemas go out as
function declarations, function calls come back, results are dispatched by tool name.

**Tool schemas need `parameters_json_schema`, not `parameters`.** The migration server's
schemas use `$defs`/`$ref`, which the OpenAPI-subset `parameters` field rejects.

**Async tools need backoff.** `translate_query` returns `RUNNING` and the model re-polls
instantly, burning every turn before the translation finishes. The loop detects an
identical repeated call and sleeps with exponential backoff (1s, 2s, 4s, 8s), which gets
a result by the third or fourth poll.

**Required arguments need to be in the prompt.** Gemini omitted the required
`targetDialect`, and the server's only complaint was "Request contains an invalid
argument" — no field name, nothing to correct with. The prompt now states both dialects.

**Don't ask Gemini for a markdown table.** It pads cells with hundreds of spaces and
hits `max_output_tokens` mid-table. A bullet list produces the same information.

**Turn off inline images.** The Mermaid server is started with
`MERMAID_MAX_INLINE_BYTES=0` so it returns the saved path instead of base64 PNG — Gemini
reads tool results as text, so an inline image would just be wasted tokens.

## Adapting it

Point it at your own file and set `--dialect`; the migration service handles Teradata,
Bteq, Redshift, Snowflake, Oracle, HiveQL, Impala, SparkSQL, Netezza, AzureSynapse,
Vertica, SQLServer, Presto, MySQL, Postgresql, Db2, SQLite and Greenplum.

To exercise the data-transfer tools, ask for something in that domain ("what transfer
configs exist, and when did each last run?"). They are already registered and the model
will reach for them.

For accurate translation on real workloads, generate a metadata zip from the source
warehouse and pass `metadataFilePath`. Without it every run logs `RelationNotFound`,
because the service has no schema for the tables being referenced — translation still
succeeds, but it is working blind about types and cardinality.
