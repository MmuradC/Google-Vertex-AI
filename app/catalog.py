"""The MCP servers you can turn on without writing a spec.

Built-in specs live in code, not in `servers.json`. Only the *difference* a user
makes to one is stored, so a fix here reaches an existing install instead of
being shadowed by a stale copy on disk.

Three of these are this repo's own servers and need no download. The rest are
published packages fetched by `npx`/`uvx` on first use — which is why almost
everything ships disabled: the catalogue is a menu, not a startup cost.
"""

from __future__ import annotations

import config
from specs import Policy, ServerSpec, Transport

PY = str(config.VENV_PY)

# The reference servers under `modelcontextprotocol/servers` are written against
# the mcp 1.x Python SDK and none of them cap the dependency — they all just ask
# for `mcp>=1.x`. So uv resolves 2.0 and they die before serving anything:
# `McpError` was renamed `MCPError`, and `Server.list_tools` / `list_resources`
# are gone. Pinning here binds only the server uvx launches; this app's own
# environment is untouched. Drop the pin from a server once it ships an mcp 2.x
# release. `markitdown-mcp` and `mcp-pandoc` are fine and are deliberately not
# pinned.
MCP1 = ("--with", "mcp<2")


def _repo(sid: str, label: str, category: str, description: str, script: str, **kw) -> ServerSpec:
    return ServerSpec(
        id=sid,
        label=label,
        category=category,
        description=description,
        source="builtin",
        transport=Transport(kind="stdio", command=PY, args=[script], **kw.pop("transport", {})),
        **kw,
    )


def builtin() -> list[ServerSpec]:
    return [
        # -- this repo -------------------------------------------------------
        _repo(
            "sql-report",
            "SQL report pipeline",
            "database",
            "Plain language to an Excel report over BigQuery: schema search, "
            "column profiling, a cleaning plan, a priced query, a workbook.",
            str(config.SERVERS / "sql-report-mcp" / "src" / "index.py"),
            enabled=True,
            notes="Needs the RAG index built once (build_schema_index).",
            transport={"env": {"REPORT_OUTPUT_DIR": str(config.REPORTS)}},
        ),
        _repo(
            "bigquery",
            "BigQuery",
            "database",
            "Browse datasets and tables, describe schemas, price a query, run a "
            "read. Also builds the 5G sample warehouse.",
            str(config.SERVERS / "bigquery-mcp" / "src" / "index.py"),
            enabled=True,
        ),
        _repo(
            "excel",
            "Excel export",
            "fileformat",
            "SQL or rows to a typed .xlsx workbook with a provenance sheet.",
            str(config.SERVERS / "excel-mcp" / "src" / "index.py"),
            enabled=True,
            transport={"env": {"EXCEL_OUTPUT_DIR": str(config.REPORTS)}},
        ),
        ServerSpec(
            id="mermaid",
            label="Mermaid diagrams",
            category="diagram",
            description="Pick the right one of 29 Mermaid diagram types for a "
            "request and return the diagram, which the chat then draws.",
            source="builtin",
            enabled=True,
            notes="Asks which diagram type to use when the request is ambiguous. "
            "Returns diagram source, not a PNG — the chat renders it. Set "
            "MERMAID_OUTPUT=file here if you want image files on disk instead.",
            transport=Transport(
                kind="stdio",
                command="node",
                args=[str(config.SERVERS / "mermaid-mcp" / "src" / "index.js")],
                cwd=str(config.SERVERS / "mermaid-mcp"),
                # `code` is this server's mode for clients that render Mermaid
                # themselves: it returns a ```mermaid block and writes nothing,
                # so Chromium is never launched and a call takes milliseconds
                # instead of ~3s. The chat draws the block, so a saved PNG would
                # be a file nobody opens.
                env={
                    "MERMAID_OUTPUT": "code",
                    "MERMAID_CHARTS_DIR": str(config.CHARTS),
                },
            ),
        ),
        # -- Google-managed, remote -------------------------------------------
        ServerSpec(
            id="bq-migration",
            label="BigQuery migration",
            category="cloud",
            description="Google-managed: translate Teradata, Snowflake, Oracle "
            "and 15 other dialects to GoogleSQL.",
            source="builtin",
            notes="Authenticates with your own Application Default Credentials.",
            transport=Transport(
                kind="http",
                url="https://bigquerymigration.googleapis.com/mcp",
                auth="google-adc",
            ),
        ),
        ServerSpec(
            id="bq-datatransfer",
            label="BigQuery Data Transfer",
            category="cloud",
            description="Google-managed: inspect scheduled ingestion — transfer "
            "configs and their runs.",
            source="builtin",
            transport=Transport(
                kind="http",
                url="https://bigquerydatatransfer.googleapis.com/mcp",
                auth="google-adc",
            ),
        ),
        # -- filesystem -------------------------------------------------------
        ServerSpec(
            id="filesystem",
            label="Filesystem",
            category="filesystem",
            description="Read, write and search files anywhere under its root, "
            "which is your home directory unless CHAT_FS_ROOT says otherwise.",
            source="builtin",
            notes=f"Root: {config.FS_ROOT} — this server can read and write "
            "anything under it, credentials and dotfiles included. Set "
            "CHAT_FS_ROOT to narrow it.",
            transport=Transport(
                kind="stdio",
                command="npx",
                args=["-y", "@modelcontextprotocol/server-filesystem", str(config.FS_ROOT)],
            ),
            policy=Policy(confirm="destructive"),
        ),
        ServerSpec(
            id="git",
            label="Git",
            category="filesystem",
            description="Read a git repository: status, log, diff, show.",
            source="builtin",
            notes=f"Repository: {config.GIT_REPO} — set CHAT_GIT_REPO to open a "
            "different one. It must be a directory with its own .git. Read-only: "
            "the writing tools are not exposed.",
            transport=Transport(
                kind="stdio",
                command="uvx",
                args=[*MCP1, "mcp-server-git", "--repository", str(config.GIT_REPO)],
            ),
            # An allow-list, because the confirmation policy cannot be relied on
            # here: this server annotates git_commit, git_add, git_checkout and
            # git_create_branch as `destructiveHint=False`, and they do not match
            # `chat.DESTRUCTIVE_NAME` either — it is anchored, and every name
            # starts with `git_`. So all four would run unconfirmed, and
            # git_checkout discards uncommitted work. The description above only
            # ever promised reading; this makes that true, and a future release
            # adding git_push cannot slip in behind it.
            policy=Policy(
                tool_allow=[
                    "git_status",
                    "git_diff_unstaged",
                    "git_diff_staged",
                    "git_diff",
                    "git_log",
                    "git_show",
                    "git_branch",
                ]
            ),
        ),
        # -- web ---------------------------------------------------------------
        ServerSpec(
            id="fetch",
            label="Fetch (web)",
            category="fetch",
            description="Fetch a URL and convert the page to Markdown for reading.",
            source="builtin",
            transport=Transport(
                kind="stdio", command="uvx", args=[*MCP1, "mcp-server-fetch"]
            ),
        ),
        # -- GitHub ------------------------------------------------------------
        _repo(
            "github-search",
            "GitHub search & clone",
            "github",
            "Search GitHub for repositories and clone one to disk. Search needs "
            "no token; clones land in the clone root and nowhere else.",
            str(config.SERVERS / "github-mcp" / "src" / "index.py"),
            enabled=True,
            notes=f"Clones to {config.CLONE_ROOT} — set GIT_CLONE_ROOT to change it. "
            "GITHUB_TOKEN is optional and only raises the search rate limit.",
            # Optional: search works without it, it only raises the rate limit.
            transport={
                "env": {
                    "GIT_CLONE_ROOT": str(config.CLONE_ROOT),
                    "GITHUB_TOKEN": "${GITHUB_TOKEN?}",
                }
            },
            policy=Policy(confirm="destructive"),
        ),
        ServerSpec(
            id="github",
            label="GitHub",
            category="github",
            description="Issues, pull requests, code search and file contents "
            "over the GitHub API.",
            source="builtin",
            notes="Needs GITHUB_TOKEN in .env. If the remote endpoint refuses "
            "the token, try the github-local spec instead.",
            transport=Transport(
                kind="http",
                url="https://api.githubcopilot.com/mcp/",
                auth="bearer",
                bearer="${GITHUB_TOKEN}",
            ),
            policy=Policy(confirm="destructive"),
        ),
        ServerSpec(
            id="github-local",
            label="GitHub (local server)",
            category="github",
            description="The same API through the published stdio server, for "
            "when the hosted endpoint is not an option.",
            source="builtin",
            notes="Needs GITHUB_TOKEN in .env.",
            transport=Transport(
                kind="stdio",
                command="npx",
                args=["-y", "@modelcontextprotocol/server-github"],
                env={"GITHUB_PERSONAL_ACCESS_TOKEN": "${GITHUB_TOKEN}"},
            ),
            policy=Policy(confirm="destructive"),
        ),
        # -- datasets ----------------------------------------------------------
        _repo(
            "kaggle",
            "Kaggle datasets",
            "database",
            "Search Kaggle for datasets, read their licences and file lists, and "
            "download one. Searching needs no credentials.",
            str(config.SERVERS / "kaggle-mcp" / "src" / "index.py"),
            enabled=True,
            notes="Search, metadata and file listings work with nothing set up. "
            "Downloading needs KAGGLE_USERNAME and KAGGLE_KEY in .env (Kaggle → "
            f"Settings → API). Downloads land in {config.KAGGLE_ROOT}.",
            transport={
                "env": {
                    "KAGGLE_DOWNLOAD_ROOT": str(config.KAGGLE_ROOT),
                    "KAGGLE_USERNAME": "${KAGGLE_USERNAME?}",
                    "KAGGLE_KEY": "${KAGGLE_KEY?}",
                }
            },
            policy=Policy(confirm="destructive"),
        ),
        # -- other databases ---------------------------------------------------
        ServerSpec(
            id="postgres",
            label="PostgreSQL",
            category="database",
            description="Query a PostgreSQL database and inspect its schema.",
            source="builtin",
            notes="Needs POSTGRES_URL in .env.",
            transport=Transport(
                kind="stdio",
                command="npx",
                args=["-y", "@modelcontextprotocol/server-postgres", "${POSTGRES_URL}"],
            ),
        ),
        ServerSpec(
            id="sqlite",
            label="SQLite",
            category="database",
            description="Query a SQLite file in the workspace.",
            source="builtin",
            transport=Transport(
                kind="stdio",
                command="uvx",
                args=[
                    *MCP1,
                    "mcp-server-sqlite",
                    "--db-path",
                    str(config.WORKSPACE / "data.sqlite"),
                ],
            ),
        ),
        # -- file formats -------------------------------------------------------
        ServerSpec(
            id="markitdown",
            label="MarkItDown",
            category="fileformat",
            description="Convert PDF, Word, PowerPoint, Excel, HTML and images "
            "to Markdown.",
            source="builtin",
            transport=Transport(kind="stdio", command="uvx", args=["markitdown-mcp"]),
        ),
        ServerSpec(
            id="pandoc",
            label="Pandoc",
            category="fileformat",
            description="Convert between document formats with Pandoc.",
            source="builtin",
            notes="Needs the system `pandoc` binary installed.",
            transport=Transport(kind="stdio", command="uvx", args=["mcp-pandoc"]),
        ),
        # -- utility -------------------------------------------------------------
        ServerSpec(
            id="memory",
            label="Memory",
            category="utility",
            description="A knowledge graph the model can write to and read back "
            "across turns.",
            source="builtin",
            transport=Transport(
                kind="stdio", command="npx", args=["-y", "@modelcontextprotocol/server-memory"]
            ),
        ),
        ServerSpec(
            id="time",
            label="Time",
            category="utility",
            description="Current time and timezone conversion.",
            source="builtin",
            transport=Transport(
                kind="stdio", command="uvx", args=[*MCP1, "mcp-server-time"]
            ),
        ),
    ]


CATEGORY_LABELS = {
    "database": "Database",
    "filesystem": "Filesystem",
    "cloud": "Cloud",
    "github": "GitHub",
    "fetch": "Fetch (web)",
    "fileformat": "File format",
    "diagram": "Diagrams",
    "utility": "Utility",
    "custom": "Your own",
}
