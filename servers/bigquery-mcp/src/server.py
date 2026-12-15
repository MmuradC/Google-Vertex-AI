"""Direct BigQuery access: browse the schema, price a query, run a read.

Where `../sql-report-mcp` is a guided pipeline that walks a model from a
plain-language request to a workbook, this server is the plain door: the tools
map one-to-one onto BigQuery operations and hold no state between calls.

Two things are deliberately separated. `run_query` only reads, and refuses
anything else outright. Writing is `run_warehouse_script`, which takes a name
from a fixed list rather than SQL from the caller, and is annotated destructive
so a client can ask the user first.
"""

from __future__ import annotations

import pathlib
import re

from mcp.server.mcpserver import MCPServer
from mcp_types import ToolAnnotations

from bqcore import bq, guard

# warehouse/ sits beside servers/ in the repo.
WAREHOUSE = pathlib.Path(__file__).resolve().parents[3] / "warehouse"

# The only statements this server will run that are not reads. Named, not
# supplied — the caller picks from this list and cannot substitute SQL.
SCRIPTS = {
    "01_schema.sql": "Create the datasets and the empty tables.",
    "02_seed.sql": "Generate and load the sample data. Truncates the tables first.",
    "04_wide_fact.sql": "Build the 500,000-row wide evaluation table.",
}

MAX_ROWS_CEILING = 5000

INSTRUCTIONS = """
Read BigQuery directly. Start with list_datasets and list_tables to find out
what exists, describe_table to see columns and how the table is partitioned,
then run_query.

Two rules worth knowing before you write SQL:

- Qualify every table as `project.dataset.table`, in backticks.
- dry_run before an unfamiliar query. It reports what the query would scan and
  is the only syntax check that happens before anything is billed.

run_query reads and nothing else. To create or load the 5G sample warehouse,
call run_warehouse_script — it writes, so ask the user before you do.
""".strip()

server = MCPServer(name="bigquery-mcp", version="1.0.0", instructions=INSTRUCTIONS)

READ_ONLY = ToolAnnotations(read_only_hint=True, open_world_hint=True)


# ---------------------------------------------------------------------------
# Rendering — text, not JSON: this goes into a model's context.
# ---------------------------------------------------------------------------


def _table(result: bq.QueryResult, limit: int = 50) -> str:
    if not result.columns:
        return "(no columns)"
    names = result.column_names
    rows = [[("" if r.get(n) is None else str(r.get(n))) for n in names] for r in result.rows[:limit]]
    widths = [
        min(max([len(n)] + [len(r[i]) for r in rows] or [len(n)]), 34)
        for i, n in enumerate(names)
    ]
    out = ["  ".join(n[:34].ljust(w) for n, w in zip(names, widths))]
    out.append("  ".join("-" * w for w in widths))
    out.extend("  ".join(c[:34].ljust(w) for c, w in zip(r, widths)) for r in rows)
    if result.total_rows > len(rows):
        out.append(f"... {result.total_rows:,} rows total, {len(rows)} shown")
    return "\n".join(out)


def _cost(result: bq.QueryResult) -> str:
    parts = [f"{result.total_rows:,} rows", f"scanned {result.bytes_processed / 1024**2:.1f} MiB"]
    if result.cache_hit:
        parts.append("cache hit")
    if result.dml_rows is not None:
        parts.append(f"{result.dml_rows:,} rows affected")
    return " · ".join(parts)


def _split_fqn(table: str) -> tuple[str, str]:
    """Accept `dataset.table` or `project.dataset.table`, with or without backticks."""
    parts = table.replace("`", "").strip().split(".")
    if len(parts) == 2:
        return parts[0], parts[1]
    if len(parts) == 3:
        return parts[1], parts[2]
    raise ValueError(f"expected dataset.table or project.dataset.table, got {table!r}")


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------


@server.tool(
    title="List datasets",
    description="Every dataset in the project this server is pointed at.",
    annotations=READ_ONLY,
)
def list_datasets() -> str:
    names = bq.list_datasets()
    if not names:
        return f"Project {bq.PROJECT} has no datasets, or this account cannot see them."
    return f"{bq.PROJECT} — {len(names)} datasets:\n" + "\n".join(f"  {n}" for n in names)


@server.tool(
    title="List tables",
    description=(
        "Tables and views in a dataset, with row counts and sizes. Omit the "
        "dataset to list every table in the project."
    ),
    annotations=READ_ONLY,
)
def list_tables(dataset: str | None = None) -> str:
    datasets = [dataset] if dataset else bq.list_datasets()
    datasets = [d for d in datasets if d != "INFORMATION_SCHEMA"]
    if not datasets:
        return "No datasets to list."

    blocks = []
    for name in datasets:
        try:
            result = bq.query(
                f"""
                SELECT table_id, row_count, size_bytes, type
                  FROM `{bq.PROJECT}.{name}.__TABLES__`
                 ORDER BY table_id
                """,
                max_rows=1000,
            )
        except bq.CloudError as err:
            blocks.append(f"{name}: unreadable ({err})")
            continue

        lines = [f"{name} — {len(result.rows)} tables"]
        for row in result.rows:
            kind = {1: "table", 2: "view", 3: "external"}.get(row.get("type"), "?")
            rows_ = row.get("row_count") or 0
            size = (row.get("size_bytes") or 0) / 1024**2
            lines.append(f"  {row['table_id']:<32} {rows_:>12,} rows  {size:>8.1f} MiB  {kind}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


@server.tool(
    title="Describe table",
    description=(
        "Columns, types, nullability, partitioning and clustering for one table. "
        "Takes `dataset.table` or `project.dataset.table`."
    ),
    annotations=READ_ONLY,
)
def describe_table(table: str) -> str:
    dataset, name = _split_fqn(table)
    columns = bq.query(
        f"""
        SELECT c.column_name, c.data_type, c.is_nullable,
               c.is_partitioning_column, c.clustering_ordinal_position
          FROM `{bq.PROJECT}.{dataset}.INFORMATION_SCHEMA.COLUMNS` c
         WHERE c.table_name = {bq.quote(name)}
         ORDER BY c.ordinal_position
        """,
        max_rows=1000,
    )
    if not columns.rows:
        return f"No table {dataset}.{name} in project {bq.PROJECT}."

    sizes = bq.query(
        f"""
        SELECT row_count, size_bytes
          FROM `{bq.PROJECT}.{dataset}.__TABLES__`
         WHERE table_id = {bq.quote(name)}
        """,
        max_rows=1,
    )

    lines = [f"{bq.PROJECT}.{dataset}.{name}"]
    if sizes.rows:
        row = sizes.rows[0]
        lines.append(
            f"  {row.get('row_count') or 0:,} rows, "
            f"{(row.get('size_bytes') or 0) / 1024**2:.1f} MiB"
        )

    partition = [r["column_name"] for r in columns.rows if r.get("is_partitioning_column") == "YES"]
    cluster = [
        r["column_name"]
        for r in sorted(
            (r for r in columns.rows if r.get("clustering_ordinal_position")),
            key=lambda r: r["clustering_ordinal_position"],
        )
    ]
    if partition:
        lines.append(f"  partitioned by {', '.join(partition)}")
    if cluster:
        lines.append(f"  clustered by {', '.join(cluster)}")

    lines.append("")
    lines.append("  column                          type            null")
    for row in columns.rows:
        lines.append(
            f"  {row['column_name']:<30}  {row['data_type']:<14}  "
            f"{'yes' if row['is_nullable'] == 'YES' else 'no'}"
        )
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Querying
# ---------------------------------------------------------------------------


@server.tool(
    title="Price a query",
    description=(
        "Bytes the query would scan, without running it. Also the only syntax "
        "check that happens before anything is billed."
    ),
    annotations=READ_ONLY,
)
def dry_run(sql: str) -> str:
    scanned = bq.dry_run(sql)
    line = f"Would scan {scanned / 1024**2:.1f} MiB ({scanned:,} bytes)."
    if scanned > bq.MAX_BYTES_BILLED:
        line += (
            f"\nOver the {bq.MAX_BYTES_BILLED / 1024**3:.1f} GiB ceiling — "
            "run_query would refuse this."
        )
    return line


@server.tool(
    title="Run a query",
    description=(
        "Run a read-only query and return the rows. Refuses anything that "
        "writes. Every query is dry-run first and rejected if it would scan "
        "more than the byte ceiling."
    ),
    annotations=READ_ONLY,
)
def run_query(sql: str, max_rows: int = 100) -> str:
    guard.require_read_only(sql)

    scanned = bq.dry_run(sql)
    if scanned > bq.MAX_BYTES_BILLED:
        raise ValueError(
            f"query would scan {scanned / 1024**3:.1f} GiB, over the "
            f"{bq.MAX_BYTES_BILLED / 1024**3:.1f} GiB ceiling. Narrow the time "
            "range or the columns."
        )

    result = bq.query(sql, max_rows=min(max_rows, MAX_ROWS_CEILING))
    return f"{_cost(result)}\n\n{_table(result, limit=min(max_rows, 200))}"


# ---------------------------------------------------------------------------
# The sample warehouse
# ---------------------------------------------------------------------------

_HEADER = re.compile(r"^-- ={10,}\n((?:^--.*\n)+?)^-- ={10,}\n", re.M)


def _saved_queries() -> list[dict]:
    path = WAREHOUSE / "03_queries.sql"
    if not path.exists():
        return []
    parts = _HEADER.split(path.read_text())
    out = []
    for header, sql in zip(parts[1::2], parts[2::2]):
        lines = [line.lstrip("-").strip() for line in header.strip().splitlines()]
        title = lines[0] if lines else "query"
        out.append(
            {
                "number": title.split(".", 1)[0].strip(),
                "title": title,
                "note": " ".join(lines[1:]).strip(),
                "sql": sql.strip().rstrip(";").strip(),
            }
        )
    return out


@server.tool(
    title="List the shipped queries",
    description="The eight analytical queries that ship with the 5G warehouse.",
    annotations=READ_ONLY,
)
def list_saved_queries() -> str:
    queries = _saved_queries()
    if not queries:
        return f"No 03_queries.sql under {WAREHOUSE}."
    lines = [f"{len(queries)} queries in warehouse/03_queries.sql:"]
    for q in queries:
        lines.append(f"  {q['title']}")
        if q["note"]:
            lines.append(f"      {q['note'][:110]}")
    lines.append("\nget_saved_query(number) returns the SQL.")
    return "\n".join(lines)


@server.tool(
    title="Get a shipped query",
    description="The SQL of one shipped query, by its number, ready to run or edit.",
    annotations=READ_ONLY,
)
def get_saved_query(number: int) -> str:
    queries = _saved_queries()
    match = next((q for q in queries if q["number"] == str(number)), None)
    if match is None:
        raise ValueError(f"no query {number} — there are {len(queries)}")
    return f"{match['title']}\n\n{match['sql']}"


@server.tool(
    title="Build the sample warehouse",
    description=(
        "Run one of the warehouse build scripts. THIS WRITES TO BIGQUERY: "
        "01_schema.sql creates datasets and tables, 02_seed.sql truncates them "
        "and loads 150,000 generated sessions, 04_wide_fact.sql builds a "
        "500,000-row evaluation table. Ask the user before calling this."
    ),
    annotations=ToolAnnotations(
        read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=True
    ),
)
def run_warehouse_script(script: str) -> str:
    if script not in SCRIPTS:
        raise ValueError(f"unknown script {script!r} — one of {', '.join(SCRIPTS)}")
    path = WAREHOUSE / script
    if not path.exists():
        raise ValueError(f"{path} is missing")

    result = bq.execute(path.read_text())
    lines = [f"Ran {script} — {SCRIPTS[script]}", f"  {_cost(result)}"]
    if result.rows:
        lines.append("")
        lines.append(_table(result, limit=25))
    return "\n".join(lines)
