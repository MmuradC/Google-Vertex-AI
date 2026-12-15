# sql-report-mcp

An MCP server that turns a request in plain language into an Excel report from
BigQuery, one stage at a time.

It does not write the SQL. It does the parts a language model cannot do for
itself — read the live schema, find the right tables by meaning, measure the
data, cost and run the query, write the workbook — and leaves choosing the
metric and writing the SELECT to the model driving it.

## The pipeline

| Stage | Tool | What it actually does |
| --- | --- | --- |
| Understanding the system prompt | *(MCP handshake)* | The server's `instructions` set the order and the two rules that matter |
| Understanding the prompt | `start_report` | Reads time windows, aggregations and row limits off the wording, in English and Turkish |
| RAG vector table | `start_report`, `search_schema` | `VECTOR_SEARCH` over Vertex AI embeddings of every table, re-ranked against keyword overlap |
| SQL schema inspection | `inspect_tables` | Columns, types, partition and cluster keys, join candidates — and the real distinct values in each column |
| Selecting the SQL needed | `inspect_tables` | Shared columns across the chosen tables, offered as join keys |
| Feature selection | `profile_columns` | Null rate, distinct count, quartiles, and a keep/drop verdict per column |
| Cleaning | `cleaning_plan` | Null handling, outlier bounds, dead-status filters, a duplicate check on the apparent grain |
| Processing the data | `run_report_query` | Dry-run cost, write refusal, byte ceiling, then execution |
| Excel document | `export_excel` | Data, provenance and SQL, on three sheets |

`build_schema_index`, `schema_index_status` and `list_reports` handle maintenance.

## Install

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
```

Needs `gcloud auth application-default login`, the `aiplatform` and `bigquery`
APIs enabled, and read access to the datasets you want to report on.

## Build the index

Once, before the first report — and again whenever the schema changes:

```bash
.venv/bin/python -c "import sys; sys.path[:0]=['src','../_shared']; import catalog; print(catalog.build_index())"
```

Or just ask the client to call `build_schema_index`. It reads every table's
schema, embeds one document per table with Vertex AI, and writes the vectors to
`analytics.schema_embeddings`. Four tables take a few seconds; the
`INFORMATION_SCHEMA` reads are free.

## Two ways to run it

**Stdio** (default) — the client spawns the server as a child process.

```bash
.venv/bin/python src/index.py
```

**Streamable HTTP** — for clients that want a URL.

```bash
.venv/bin/python src/http_server.py
```

Listens on `http://127.0.0.1:8766/mcp`. Requests whose `Host` is not in
`REPORT_ALLOWED_HOSTS` (default `127.0.0.1,localhost`), or whose `Origin` is not
in `REPORT_ALLOWED_ORIGINS` (default: empty), get a 403. Binding to loopback is
not by itself protection — any page in the browser can post to 127.0.0.1 — and
that matters more here than for a rendering server, because this one reads
whatever the invoking Google credentials can reach.

### In the llama.cpp Web UI

llama-server's chat UI can drive MCP servers, but it runs in a browser, so it
needs one of two things. The easy path is llama.cpp's own proxy — the browser
talks to llama-server, llama-server talks to this server, and no cross-origin
request happens at all:

```bash
llama-server -m ~/models/... --webui-mcp-proxy --jinja --host 127.0.0.1 --port 8080
```

```bash
.venv/bin/python src/http_server.py
```

Then add `http://127.0.0.1:8766/mcp` in the UI's MCP server dialog. Nothing else
to configure: proxied requests arrive without an `Origin` header, which is
allowed.

To let the page reach this server **directly**, name its origin — the port the
web UI is served from, not the one this server listens on:

```bash
REPORT_ALLOWED_ORIGINS="http://127.0.0.1:8080" .venv/bin/python src/http_server.py
```

That switches on CORS for exactly those origins and exposes the `mcp-session-id`
header the client needs to hold a session. Every origin listed is a page that
can read the warehouse, which is why the list is empty by default.

### On Vertex AI

Two different things, depending on where the agent runs.

**Locally, against Gemini on Vertex AI** — this is what `clients/report_agent.py`
already does, and it needs no deployment: the model is remote, the MCP server is
a local child process, and your own ADC does the talking. Start there.

**Deployed on Agent Engine**, the server has to be somewhere Google Cloud can
reach it, which `127.0.0.1` is not. Put this HTTP entry point on Cloud Run and
connect with ADK's `MCPToolset` and `StreamableHTTPConnectionParams`. Three
things to get right before it works:

- **Authentication.** A public URL that reads your whole warehouse is not
  something to leave open. Deploy the service private and give the Agent Engine
  service account `roles/run.invoker`, rather than widening
  `REPORT_ALLOWED_ORIGINS`, which is a browser control and not an auth control.
- **Credentials.** In Cloud Run there is no `gcloud auth application-default
  login`; the runtime service account is the identity, and it needs BigQuery
  read plus `roles/aiplatform.user` for the embedding calls.
- **The reports directory is ephemeral.** Cloud Run's filesystem does not
  survive the instance. Point `REPORT_OUTPUT_DIR` at a mounted GCS bucket, or
  the workbook is written and then lost.

Worth knowing before you try: `../../examples/migration-assistant` documents that a live MCP
`ClientSession` cannot be deep-copied, which is the same failure that breaks
ADK's `McpToolset` on Agent Engine. If you hit it, the fix is the one that file
uses — drive the tool loop explicitly instead of handing the session to the SDK.

## Register the server

Claude Code, from any directory:

```bash
claude mcp add sql-report --scope user -- "<repo-root>/servers/sql-report-mcp/.venv/bin/python" "<repo-root>/servers/sql-report-mcp/src/index.py"
```

Or by hand, in `.mcp.json` / `claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "sql-report": {
      "command": "<repo-root>/servers/sql-report-mcp/.venv/bin/python",
      "args": ["<repo-root>/servers/sql-report-mcp/src/index.py"]
    }
  }
}
```

Point `command` at the venv's Python, not the system one — the server needs
`mcp`, `openpyxl` and `google-auth` on its path.

## Driving it with something other than Claude

`clients/report_agent.py` runs the whole pipeline under a model you pick. Same
MCP server, same tool loop, same prompt — the only thing behind the backend
interface is "hand the model some tools and read back what it wants to call".

**Gemini on Vertex AI:**

```bash
.venv/bin/python clients/report_agent.py "son 30 günde bölge bazında gecikme raporu"
```

**A local model**, or anything else serving an OpenAI-compatible
`/v1/chat/completions` — llama.cpp, LM Studio, Ollama, vLLM:

```bash
llama-server \
  -m ~/models/Qwen3.6-35B-A3B-GGUF/Qwen3.6-35B-A3B-UD-Q4_K_M.gguf \
  -ngl 99 -ncmoe 37 \
  -c 131072 -fa on -ctk q8_0 -ctv q8_0 \
  -t 14 --load-mode none -np 1 --jinja \
  --host 127.0.0.1 --port 8080
```

```bash
.venv/bin/python clients/report_agent.py --backend local --model qwen3.6 --ctx 131072 "son 30 günde bölge bazında gecikme raporu"
```

Four of those flags are doing real work on a 22 GB MoE with 6 GB of VRAM.
`-ngl 99 -ncmoe 37` puts everything on the GPU except the expert weights of the
first 37 layers, so VRAM holds the attention path and RAM holds the experts —
only ~3B parameters are active per token, so the CPU side stays cheap.
`-ctk q8_0 -ctv q8_0` is what makes a 128k window affordable; at full precision
the KV cache alone would not fit. `--load-mode none` skips mmap, which matters
because llama.cpp warns that CPU tensor overrides and mmap work against each
other. And `--jinja` is not optional at all: without it llama.cpp falls back to
a template that cannot emit tool calls.

Point `--base-url` elsewhere for a different server, and `--ctx` at whatever
window the model actually has — the agent warns before the server starts
silently dropping the front of the conversation.

The whole pipeline costs about 4.5k tokens of context before the model writes
any SQL — roughly 1.2k for the tool schemas and 3.3k for the four stage results
— so 16k is comfortable and 8k is not. Tool results are truncated at
`REPORT_AGENT_MAX_TOOL_CHARS` (8000) to keep one wide `inspect_tables` call from
eating a small window; with a 128k context, raise it or drop it entirely.

## What a run looks like

```
  [1] start_report("son 30 günde bölge ve dilim bazında ortalama gecikme raporu")
        -> "son 30 günde" means last 30 days
           AVG(x) implied
           core_5g.pdu_session_records (0.63), ran.gnodeb_cells (0.55), ...
  [2] inspect_tables([pdu_session_records, gnodeb_cells, network_slices])
        -> release_cause values: AUTH_FAILURE, HANDOVER_FAILURE, NORMAL_RELEASE, ...
           region_nm values: Akdeniz, Ege, Guneydogu, Ic Anadolu, Marmara
           shared: gnb_id, slice_sst
  [3] profile_columns(pdu_session_records, [dl_latency_ms, ...])
        -> dl_latency_ms: keep, 0.0% null, median 33.74, p99 221.15
  [4] cleaning_plan(gnodeb_cells)
        -> cell_status includes DECOMMISSIONED rows
  [5] run_report_query(prompt, "SELECT ...")
        -> handle: report_1, 25 rows, scanned 9.9 MiB
  [6] export_excel(handle="report_1", notes=["Excludes DECOMMISSIONED cells."])
        -> reports/smoke_5g_regional_kpi.xlsx
```

## The workbook

Three sheets, because a spreadsheet that gets forwarded has no other way to say
where its numbers came from.

- **Report** — the data, typed. Integers, floats, dates and timestamps are real
  Excel types with formats sized to the values, not strings. Frozen header,
  autofilter, sensible column widths.
- **Summary** — the prompt, the source tables, the job id, bytes scanned, when it
  ran, the cleaning notes you passed, and a profile of every column that landed.
- **SQL** — the query, readable, so the report can be reproduced or argued with.

## Guardrails

- `run_report_query` refuses anything that is not a read.
- Every query is dry-run first: that is the cost check *and* the only syntax
  check that happens before anything is billed.
- Queries scanning more than `REPORT_MAX_BYTES_BILLED` (20 GiB) are rejected
  rather than run, and BigQuery enforces the same ceiling server-side.
- Profiling a table over `REPORT_PROFILE_SCAN_LIMIT` (2 GiB) switches to
  `TABLESAMPLE` and says so in the output.
- Table and column names from the model are resolved against the harvested
  schema before they reach a query, so an unknown name is an error rather than
  an interpolation.

## Configuration

| Variable | Default | |
| --- | --- | --- |
| `GOOGLE_CLOUD_PROJECT` | **required** | Project holding both the data and the index |
| `GOOGLE_CLOUD_LOCATION` | `us-central1` | Vertex AI region for embeddings |
| `REPORT_INDEX_DATASET` | `analytics` | Where the vector table lives |
| `REPORT_INDEX_TABLE` | `schema_embeddings` | |
| `REPORT_EMBED_MODEL` | `gemini-embedding-001` | |
| `REPORT_EMBED_DIMS` | `768` | |
| `REPORT_MAX_BYTES_BILLED` | 20 GiB | Ceiling on any single query |
| `REPORT_PROFILE_SCAN_LIMIT` | 2 GiB | Above this, profiling samples |
| `REPORT_OUTPUT_DIR` | `reports/` | Where workbooks are written |
| `REPORT_HTTP_HOST` / `_PORT` / `_PATH` | `127.0.0.1` / `8766` / `/mcp` | |
| `REPORT_ALLOWED_HOSTS` | `127.0.0.1,localhost` | Host headers this server answers to |
| `REPORT_ALLOWED_ORIGINS` | *(empty)* | Browser origins allowed to drive it; enables CORS |
| `REPORT_AGENT_MAX_TOOL_CHARS` | `8000` | Tool-result truncation in `clients/report_agent.py` |

## Test it

```bash
.venv/bin/python scripts/smoke_test.py
```

Spawns the server over real MCP stdio, walks all ten tools against live
BigQuery, and opens the workbook that comes out — 26 checks, including that a
`DELETE` is refused and that the numbers landed as numbers rather than text.
`--keep-index` skips the rebuild.

For a harder target, `../../warehouse/04_wide_fact.sql` builds
`core_5g.session_detail_records`: 500,000 rows and 30 columns over 90 days,
carrying six deliberate data-quality defects — redelivered ids, an unpopulated
column, a mostly-null column, heavy-tailed latency, non-production record
statuses. Each one is something a stage here is supposed to catch, and a report
written without dealing with them is wrong in a way that still looks plausible.
Run it, call `build_schema_index` again, then point `profile_columns` and
`cleaning_plan` at the table and check they find all six.

## Things this had to work around

Each of these cost a debugging cycle and is worth knowing before you build your own.

**Project-wide `INFORMATION_SCHEMA` needs more rights than reading the data
does.** `region-us.INFORMATION_SCHEMA.TABLES` is the obvious way to harvest a
whole project in one query, and it returns 403 unless the account has
`tables.list` on *every* dataset in the region — including ones it cannot
otherwise see. Harvesting per dataset and stitching the results with `UNION ALL`
needs only the grants you already have, and those views are free either way.

**Vector search alone puts the wrong table first.** Embedding one document per
table and ranking by cosine distance sent "which cells fail handovers the most"
to a 60-row dimension table, with the fact table that actually has
`handover_failures` in third place. Two things fixed it: embedding a
description-and-column-names document rather than the full schema rendering —
row counts and partition keys are identical noise across every table, and they
drag all the vectors toward a common centre — and blending in literal token
overlap, which is exactly the signal a prompt naming a column outright provides
and a dense vector throws away. Top-1 accuracy went from 2/6 to 5/6 on the
sample prompts.

**Turkish suffixes defeat `\b`.** "last 7 days" is `son 7 gün`, but nobody writes
the bare stem — it arrives as `son 7 günün`, and `\bg[üu]n\b` matches none of it.
The Turkish patterns end in `\w*` instead. Where the stem is also the prefix of a
common unrelated word the suffixes are spelled out, so `dün` (yesterday) does not
fire on `dünya` (world).

**Do not name a module after a standard library one.** `src/` goes on
`sys.path` ahead of the standard library, so `src/http.py` was what Starlette got
when it imported `http`, and the server died on a circular import before serving
anything. It is `http_server.py`.

**`mcp` 2.0 is not 1.x.** `FastMCP` is now `MCPServer` under
`mcp.server.mcpserver`, host and port are keyword arguments to `run()` rather
than fields on `settings`, and every model field is snake_case — `server_info`,
`input_schema`, `is_error`. `requirements.txt` pins `mcp>=2.0.0` for that reason.

**`google-auth` does not pull in `requests`.** `google.auth.transport.requests`
is the documented way to refresh credentials and it raises `ImportError` on a
clean install until `requests` is there too.

**A fixed number format hides real data.** Two decimals is right for latency in
milliseconds and wrong for volume in TB, where every row of a genuine column
reads `0.00`. The float format is sized to the smallest value actually in the
column, capped so one tiny outlier cannot make the rest unreadable.

**Table descriptions come back quoted.** `INFORMATION_SCHEMA.TABLE_OPTIONS`
stores `option_value` as a SQL literal, so a description arrives with its
quotation marks attached and has to be unwrapped before it is embedded.

**A ratio test for outliers inverts on negative columns.** The heavy-tail rule
started as `max > p99 * 3`, which is fine until a column is entirely negative.
Signal strength in dBm runs about -72 to -119, so the test read `-72 > -217` as
a heavy tail on a well-behaved column and proposed clipping at `<= -72.4` —
which would have thrown away 99% of the rows. It now compares differences, not
ratios: the tail has to sit more than twice the p50-to-p99 spread above the p99.
No column in the narrow fact table was negative, so the wide evaluation table in
`../../warehouse/04_wide_fact.sql` is what surfaced it.

## Adapting it to another warehouse

Set `GOOGLE_CLOUD_PROJECT`, pick a dataset for the index with
`REPORT_INDEX_DATASET`, and run `build_schema_index`. Nothing in the server
knows about 5G — the pipeline reads whatever schema it finds, and the quality of
the retrieval tracks the quality of your `OPTIONS(description = ...)` strings,
since those are most of what gets embedded.

Two things to check on a larger warehouse. Raise `REPORT_MAX_BYTES_BILLED`
deliberately rather than by reflex, since it is the only thing between a model's
`SELECT *` and your bill. And if you index more than a few hundred tables,
create a vector index on the embedding column so `VECTOR_SEARCH` stops doing a
brute-force scan:

```sql
CREATE VECTOR INDEX schema_embeddings_idx
    ON `your-project.analytics.schema_embeddings`(embedding)
OPTIONS (index_type = 'IVF', distance_type = 'COSINE');
```
