# Vertex Agent Interface

Pick a model from Vertex AI — Gemini or Claude — and give it tools. Databases,
the filesystem, the web, GitHub, Kaggle, document conversion, diagrams, or a
server of your own: turn one on and the model uses it, unprompted, whenever
your question calls for it.

```bash
./start.sh
```

That installs anything missing and opens <http://127.0.0.1:8700>.

![Vertex Agent Interface — model picker and MCP server panel](docs/screenshot.png)

## What is here

```
app/                    the chat app — server, MCP registry, model adapters, web UI
servers/                MCP servers this repo ships
  _shared/bqcore/         BigQuery client, Excel writer, read-only test
  sql-report-mcp/         plain language to an Excel report, in ten guided stages
  bigquery-mcp/           direct BigQuery: browse, price, query, build the warehouse
  excel-mcp/              SQL or rows to a typed .xlsx
  mermaid-mcp/            29 Mermaid diagram types in headless Chromium
  github-mcp/             search GitHub and clone a repository
  kaggle-mcp/             search Kaggle and download a dataset
warehouse/              the BigQuery star schema the reports run against
examples/               Gemini driving three MCP servers to migrate Teradata SQL
```

Each has its own README, including — worth reading before building something
similar — what each one had to work around.

## What you need

- Python 3.10+ and Node 20+; `uv` if you want the catalogue entries published on PyPI
- A Google Cloud project with the `aiplatform` and `bigquery` APIs enabled
- Application Default Credentials:

  ```bash
  gcloud auth application-default login
  ```

Set `GOOGLE_CLOUD_PROJECT` to your own project before launching cloud tools.

## Models

| Provider | How the list is built |
| --- | --- |
| **Gemini on Vertex AI** | Read live from the project — whatever it can call, you can pick |
| **Claude on Vertex AI Model Garden** | A fixed list, because Vertex has no Models API for third-party publishers |

Claude models must each be enabled in Model Garden first, and the region that
serves them is a separate setting (`CLAUDE_VERTEX_REGION`, default `global`) —
`us-central1` does not serve every model.

You can switch model mid-conversation. The transcript is stored in a form no
provider owns, so the next turn is rebuilt for whichever one you picked.

## MCP servers

Nineteen entries ship in the catalogue, in six categories plus this repo's own.
The ones from this repo are on by default and need no download; the rest are
fetched by `npx` or `uvx` the first time you enable them.

| Category | Servers |
| --- | --- |
| Database | sql-report *(this repo)*, bigquery *(this repo)*, kaggle *(this repo — datasets)*, PostgreSQL, SQLite |
| Filesystem | filesystem, git |
| Cloud | BigQuery migration, BigQuery Data Transfer *(Google-managed, remote)* |
| GitHub | github-search *(this repo — search and clone, no token)*, GitHub *(hosted)*, GitHub *(local server)* |
| Fetch (web) | fetch |
| File format | excel *(this repo)*, MarkItDown, Pandoc |
| Diagrams | mermaid *(this repo)* |
| Utility | memory, time |

**Your own** goes in the same panel: a command to run, or a URL to connect to,
over stdio, streamable HTTP or SSE.

### Secrets

A server spec never holds a secret. It holds `${GITHUB_TOKEN}`, and the value
lives in `.env`:

```bash
cp .env.example .env && chmod 600 .env
```

A reference written `${NAME?}` is optional — the Kaggle server searches with no
credentials at all and needs them only to download, so a missing key marks the
chip *optional* instead of stopping the server from starting.

The browser is told a variable's *name* and whether it resolved, never its
value. Every response is also run through a redaction pass on the way out —
the realistic leak is not this app printing a token, it is a misconfigured MCP
server echoing its own token back inside an error message.

## What it will not do

- **The SQL box only reads.** Writing to BigQuery is `run_warehouse_script`,
  which takes a script name from a fixed list rather than SQL from the caller.
- **Filesystem-class servers get one directory** — `app/data/workspace` — and
  a spec that tries to hand one a directory anywhere else is refused.
- **stdio servers must be a known launcher** (`npx`, `uvx`, `uv`, `node`,
  `python3`, `docker`) or an absolute path inside this repo. Without that,
  "add your own MCP server" is a text box that runs arbitrary programs.
- **Remote servers must be `https://`**, or `http://` on loopback.
- **A tool that changes something is confirmed first.** Annotations decide it
  where a server sets them; a name heuristic covers the servers that do not.
- **It refuses a Host header it does not recognise.** Loopback is not by itself
  protection — any page in a browser can POST to 127.0.0.1.

## Look and type

The interface uses the fifteen-colour Google News palette and nothing else.
Where a shade in between is needed it is one of the fifteen with opacity, never
a new hex value — `app/static/style.css` opens with the list.

The three tiers do real work rather than being decoration: on a light surface
the *strong* tier (Blue `#174EA6`, Red `#A50E0E`, Green `#0D652D`) is the
readable one and the *light* tier is the fill; on black they swap. That single
rule is the whole of the dark mode.

Two places the palette needed a decision rather than a lookup:

- **Secondary text.** Grey `#9AA0A6` on white is 2.6:1, too thin to read. Black
  at 68% opacity gets to 5.6:1 and is still, strictly, a palette colour.
- **Button labels.** White on Medium blue `#4285F4` is 3.56:1 — fine for a large
  surface, not for a 13px label. Primary buttons sit on Blue `#174EA6` (7.85:1)
  and use Medium blue as the hover, so the brand colour is the one that responds
  to you.

Every text/background pair in both themes clears WCAG AA.

Type is **Google Sans**, with `Google Sans Flex` first in the stack and Roboto
then the system font behind it — Google Sans is not redistributable, so anyone
without it installed gets the fallback. Code, JSON and tool output stay
monospace; proportional type makes columns of SQL unreadable.

## Configuration

| Variable | Default | |
| --- | --- | --- |
| `CHAT_HOST` / `CHAT_PORT` | `127.0.0.1` / `8700` | |
| `CHAT_ALLOWED_HOSTS` | `127.0.0.1,localhost` | Host headers answered to |
| `CHAT_WORKSPACE` | `app/data/workspace` | The only directory tools may touch |
| `CHAT_DATA_DIR` | `app/data` | Registered servers and conversations |
| `GOOGLE_CLOUD_PROJECT` | *(none — set it)* | Your GCP project ID |
| `GOOGLE_CLOUD_LOCATION` | `us-central1` | Vertex region for Gemini |
| `CLAUDE_VERTEX_REGION` | `global` | Separate: not every region serves Claude |
| `CHAT_MAX_TURNS` | `24` | Tool-call rounds before a turn gives up |
| `CHAT_TOOL_TIMEOUT` | `900` | Seconds a single tool call may take |
| `CHAT_IDLE_TIMEOUT` | `600` | Seconds before an unused MCP server is stopped |
| `CHAT_MAX_RUNNING` | `12` | Servers running at once; the cap evicts the longest-idle |
| `GIT_CLONE_ROOT` | `~/Downloads` | The only directory github-search may clone into |
| `GIT_CLONE_MAX_MB` | `500` | Largest repository it will clone |
| `KAGGLE_DOWNLOAD_ROOT` | `~/Downloads` | The only directory kaggle may download into |
| `KAGGLE_MAX_MB` | `500` | Largest dataset it will download |

## Without the browser

The MCP servers register with any MCP client — `.mcp.json` wires two of them
into Claude Code. The older command-line paths still work:

```bash
servers/sql-report-mcp/.venv/bin/python servers/sql-report-mcp/clients/report_agent.py "average latency by region over the last 30 days"
examples/migration-assistant/.venv/bin/python examples/migration-assistant/assistant.py examples/migration-assistant/sql/5g_network_kpi.sql
examples/migration-assistant/.venv/bin/python warehouse/run_sql.py warehouse/03_queries.sql --statement 2
```

## Verification and packaging

```bash
python3 -m unittest discover -s tests -v
python3 verify.py --require-node
python3 build_package.py --out dist
```

The offline tests do not require Google credentials or network access. See
[docs/install.md](docs/install.md), [docs/testing.md](docs/testing.md) and
[docs/troubleshooting.md](docs/troubleshooting.md).

## License

MIT. See [LICENSE](LICENSE).
