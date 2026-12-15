"""The MCP server. Transport-agnostic: see index.py (stdio) and http.py.

One tool per stage of the pipeline, in the order they are meant to be called.
The server does the parts a language model cannot do for itself — read the live
schema, measure the data, cost and run the query, write the workbook — and
leaves the parts it is good at, choosing the metric and writing the SQL, to the
model driving it.
"""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

from bqcore import bq
import catalog
from bqcore import excel
import pipeline

INSTRUCTIONS = f"""
Turns a natural-language request into an Excel report from the BigQuery
warehouse in project `{bq.PROJECT}`, one stage at a time.

Call the tools in this order. Each one hands you what the next one needs:

  1. start_report      — parses the request and finds the tables that can answer it
  2. inspect_tables    — full schema and the real values in each column
  3. profile_columns   — null rates, ranges and quartiles, to choose between columns
  4. cleaning_plan     — the cleaning decisions this data actually needs
  5. run_report_query  — you write the SELECT; this costs it, runs it, holds the rows
  6. export_excel      — writes the workbook

Two rules matter more than the rest.

Read the column values in `inspect_tables` before writing a WHERE clause. A
filter on a value that does not exist returns zero rows, and an empty report
looks exactly like a true negative.

Do not skip `cleaning_plan` and do not apply it blindly. Each rule changes the
numbers; pick the ones that belong in this report and pass the ones you took to
`export_excel` as notes, so the spreadsheet says what was excluded.

The report is only as good as its SQL. Write the query yourself, aggregate in
BigQuery rather than exporting raw rows, and check the row count that comes back
against what the request implied before you export it.
""".strip()


server = MCPServer(
    name="sql-report-mcp",
    version="1.0.0",
    instructions=INSTRUCTIONS,
)


# ---------------------------------------------------------------------------
# Rendering
#
# Tools return text rather than JSON blobs: this all goes into a model's
# context, and prose costs fewer tokens than punctuation while staying readable
# in a transcript when something needs debugging.
# ---------------------------------------------------------------------------


def _bullets(items: list[str], indent: str = "  ") -> str:
    return "\n".join(f"{indent}{item}" for item in items)


def _render_hits(hits: list[dict]) -> str:
    if not hits:
        return "No tables in the index. Run build_schema_index first."
    lines = []
    for hit in hits:
        lines.append(
            f"- {hit['object_id']}  (score {hit['score']:.3f}"
            f" — semantic {hit['vector_score']:.2f}, keyword {hit['lexical_score']:.2f})"
        )
        if hit.get("description"):
            lines.append(f"    {hit['description']}")
        lines.append(f"    {hit['row_count']:,} rows, {hit['column_count']} columns")
    return "\n".join(lines)


def _render_understanding(found: dict) -> str:
    lines = []
    window = found.get("time_window")
    if window:
        lines.append(
            f'Time window: "{window["matched"]}" means {window["means"]}\n'
            f"  predicate: {window['predicate']}\n"
            f"  substitute the timestamp column for {{col}}"
        )
    if found.get("aggregations"):
        lines.append(
            "Aggregations implied: "
            + ", ".join(
                f'"{a["matched"]}" -> {a["sql"]}' for a in found["aggregations"]
            )
        )
    if found.get("row_limit"):
        lines.append(f"Row limit asked for: {found['row_limit']}")
    if found.get("unresolved"):
        lines.append("Not stated in the request: " + "; ".join(found["unresolved"]))
    return "\n".join(lines) if lines else "Nothing to read off the wording directly."


# ---------------------------------------------------------------------------
# Stages 1-4
# ---------------------------------------------------------------------------


@server.tool(
    title="Start a report",
    description=(
        "Entry point. Give it the user's request in their own words. Parses the "
        "wording for time windows, aggregations and row limits, then searches the "
        "schema index for the tables that can answer it. Call this first."
    ),
)
def start_report(prompt: str, top_k: int = 5) -> str:
    """Stages 1-4: understand the request, retrieve candidate tables."""
    status = catalog.index_status()
    if not status.get("exists"):
        return (
            f"No schema index yet at {bq.INDEX_FQN}.\n"
            "Run build_schema_index once, then call start_report again."
        )

    found = pipeline.understand(prompt)
    hits = catalog.search(prompt, top_k)

    return "\n\n".join(
        [
            f'Request: "{prompt}"',
            "READ FROM THE WORDING\n" + _render_understanding(found),
            f"CANDIDATE TABLES (searched {status.get('tables', 0)} indexed tables)\n"
            + _render_hits(hits),
            "NEXT\n"
            "  inspect_tables on the ones you will actually use — the ranking is a\n"
            "  starting point, not a decision, and the column values it does not\n"
            "  show you are what determines whether your WHERE clause works.",
        ]
    )


@server.tool(
    title="Search the schema index",
    description=(
        "Semantic + keyword search over the indexed table descriptions and column "
        "names. Use when start_report's candidates were wrong and you want to look "
        "again with different wording."
    ),
)
def search_schema(query: str, top_k: int = 5) -> str:
    """Stage 4 on its own."""
    return _render_hits(catalog.search(query, top_k))


@server.tool(
    title="Build the schema index",
    description=(
        "Read every table's schema, embed it with Vertex AI and store the vectors "
        "in BigQuery. Run once before the first report, and again whenever the "
        "warehouse schema changes. Replaces the index; it does not append."
    ),
)
def build_schema_index(datasets: list[str] | None = None) -> str:
    """Stage 4 setup."""
    built = catalog.build_index(datasets)
    if not built["tables"]:
        return f"Nothing to index — no tables found in {datasets or 'this project'}."
    return (
        f"Indexed {built['tables']} tables from {', '.join(built['datasets'])}\n"
        f"  into {built['table']}\n"
        f"  embedded with {built['model']} at {built['dims']} dimensions"
    )


@server.tool(
    title="Schema index status",
    description="What the schema index currently holds, and when it was last built.",
)
def schema_index_status() -> str:
    status = catalog.index_status()
    if not status.get("exists"):
        return f"No index at {status['table']}. Run build_schema_index."
    return (
        f"{status['table']}\n"
        f"  {status['tables']} tables across {status['datasets']} datasets\n"
        f"  {status['model']} at {status['dims']} dimensions\n"
        f"  built {status['indexed_at']}"
    )


# ---------------------------------------------------------------------------
# Stages 5-6
# ---------------------------------------------------------------------------


@server.tool(
    title="Inspect tables",
    description=(
        "Full schema for the tables you intend to query: every column with its "
        "type and description, the partition and cluster keys, the columns shared "
        "with the other tables, and — this is the part that matters — the actual "
        "distinct values of each categorical column and the real date range of "
        "each timestamp. Read the values before you write a WHERE clause."
    ),
)
def inspect_tables(tables: list[str], sample_values: bool = True) -> str:
    """Stages 5 and 6: schema inspection and picking what to query."""
    detail = pipeline.inspect(tables, sample_values=sample_values)
    blocks = []

    for entry in detail["tables"]:
        lines = [entry["fqn"]]
        if entry["description"]:
            lines.append(f"  {entry['description']}")
        lines.append(f"  {entry['rows']:,} rows, {entry['bytes'] / 1024**2:.1f} MiB")
        if entry["partitioned_by"]:
            lines.append(
                f"  partitioned by {', '.join(entry['partitioned_by'])}"
                "  — filter on this or the query scans everything"
            )
        if entry["clustered_by"]:
            lines.append(f"  clustered by {', '.join(entry['clustered_by'])}")

        lines.append("  Columns:")
        domains = entry.get("domains") or {}
        for column in entry["columns"]:
            text = f"    {column['name']} ({column['type']})"
            if column["required"]:
                text += " NOT NULL"
            if column["description"]:
                text += f" — {column['description']}"
            lines.append(text)

            domain = domains.get(column["name"])
            if not domain:
                continue
            if "values" in domain:
                lines.append(f"        values: {', '.join(map(str, domain['values']))}")
            elif "min" in domain:
                lines.append(f"        range: {domain['min']} .. {domain['max']}")
            elif domain.get("note"):
                lines.append(f"        {domain['note']}")

        if entry.get("domains_error"):
            lines.append(f"  (could not read column values: {entry['domains_error']})")
        blocks.append("\n".join(lines))

    if detail["join_hints"]:
        blocks.append(
            "SHARED COLUMNS — candidate join keys\n"
            + _bullets(
                [
                    f"- {hint['column']} ({hint['type']}) in "
                    + ", ".join(t.split(".", 1)[1] for t in hint["tables"])
                    for hint in detail["join_hints"]
                ]
            )
            + "\n  A shared name is a hint, not proof. Confirm the join means what\n"
            "  you think before you rely on the numbers it produces."
        )

    return "\n\n".join(blocks)


# ---------------------------------------------------------------------------
# Stages 7-8
# ---------------------------------------------------------------------------


@server.tool(
    title="Profile columns",
    description=(
        "Measure candidate columns before choosing between them: null rate, "
        "distinct count, and min/quartiles/max for numerics. Returns a verdict per "
        "column — keep, drop, or keep with care — with the reason. Use this to "
        "decide which columns belong in the report."
    ),
)
def profile_columns(table: str, columns: list[str] | None = None) -> str:
    """Stage 7: feature selection."""
    measured = pipeline.profile(table, columns)
    lines = [f"{measured['table']} — {measured['rows']:,} rows"]
    if measured.get("sampled"):
        lines.append(f"  ({measured['sampled']})")

    for entry in measured["columns"]:
        head = f"  {entry['column']} ({entry['type']}) — {entry['verdict']}"
        lines.append(head)
        if entry.get("why"):
            lines.append(f"      {entry['why']}")
        detail = [
            f"nulls {entry['null_rate']:.1%}",
            f"distinct {entry['distinct']:,}",
        ]
        if "median" in entry:
            detail.append(
                f"min {entry['min']:,.2f} / p25 {entry['p25']:,.2f} / "
                f"median {entry['median']:,.2f} / p75 {entry['p75']:,.2f} / "
                f"p99 {entry['p99']:,.2f} / max {entry['max']:,.2f}"
            )
        lines.append(f"      {' · '.join(detail)}")
    return "\n".join(lines)


@server.tool(
    title="Cleaning plan",
    description=(
        "Cleaning rules derived from what this table actually contains — null "
        "handling, outlier bounds, dead-status filters, a duplicate check on the "
        "apparent grain. Each comes with a SQL fragment and the reason for it. "
        "Nothing is applied: choose which rules the report should take, and say "
        "so in the export notes."
    ),
)
def cleaning_plan(table: str, columns: list[str] | None = None) -> str:
    """Stage 8: cleaning."""
    plan = pipeline.cleaning_plan(table, columns)
    if not plan["rules"]:
        return (
            f"{plan['table']} — {plan['rows']:,} rows\n"
            "No cleaning rules suggested: no column is mostly null, constant, "
            "heavy-tailed, or carrying a dead-record status."
        )

    lines = [f"{plan['table']} — {plan['rows']:,} rows", ""]
    for rule in plan["rules"]:
        lines.append(f"[{rule['kind']}] {rule.get('column', '')}")
        lines.append(f"    why:  {rule['reason']}")
        lines.append(f"    sql:  {rule['sql']}")
        if rule.get("alternative"):
            lines.append(f"    or:   {rule['alternative']}")
        if rule.get("check"):
            lines.append(f"    check: {rule['check']}")
        lines.append("")
    lines.append(plan["note"])
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Stages 9-10
# ---------------------------------------------------------------------------


@server.tool(
    title="Run the report query",
    description=(
        "Cost, validate and run your SELECT, holding the rows for export. Rejects "
        "anything that writes, and anything that would scan more than the byte "
        "ceiling. Returns a preview and a handle to pass to export_excel. "
        "Aggregate in SQL — do not select raw rows and summarise them yourself."
    ),
)
def run_report_query(prompt: str, sql: str, max_rows: int = 5000) -> str:
    """Stage 9: processing the data."""
    report = pipeline.run(prompt, sql, max_rows=max_rows)
    result = report.result

    lines = [
        f"handle: {report.handle}",
        f"{result.total_rows:,} rows, {len(result.columns)} columns, "
        f"scanned {result.bytes_processed / 1024**2:.1f} MiB"
        + (" (cached)" if result.cache_hit else ""),
    ]
    if result.truncated:
        lines.append(
            f"holding the first {len(result.rows):,} — raise max_rows to keep more"
        )
    if not result.rows:
        lines.append(
            "\nNo rows. Before reporting this as an answer, check every WHERE value "
            "against inspect_tables — a filter on a value that does not exist looks "
            "identical to a genuine zero."
        )
        return "\n".join(lines)

    preview = result.rows[:8]
    lines.append("\npreview:")
    lines.append("  " + " | ".join(result.column_names))
    for row in preview:
        cells = []
        for name in result.column_names:
            value = row.get(name)
            cells.append("" if value is None else str(value)[:28])
        lines.append("  " + " | ".join(cells))
    if result.total_rows > len(preview):
        lines.append(f"  ... {result.total_rows:,} rows total")

    lines.append(f"\nNEXT: export_excel(handle=\"{report.handle}\")")
    return "\n".join(lines)


@server.tool(
    title="Export to Excel",
    description=(
        "Write a held result to an .xlsx workbook: the data typed and formatted, a "
        "summary sheet recording the prompt, the query, the job and a profile of "
        "what landed, and the SQL on its own sheet. Pass the cleaning decisions you "
        "took as notes — the workbook is what gets forwarded, and it should say "
        "what was excluded."
    ),
)
def export_excel(
    handle: str,
    name: str | None = None,
    sheet_name: str = "Report",
    notes: list[str] | None = None,
    tables: list[str] | None = None,
    overwrite: bool = False,
) -> str:
    """Stage 10: the workbook."""
    report = pipeline.fetch(handle)
    written = excel.write(
        prompt=report.prompt,
        sql=report.sql,
        result=report.result,
        name=name,
        sheet_name=sheet_name,
        tables=tables,
        notes=notes,
        overwrite=overwrite,
    )

    lines = [
        f"Wrote {written['path']}",
        f"  {written['rows']:,} rows x {written['columns']} columns, "
        f"{written['bytes'] / 1024:.1f} KB",
        f"  sheets: {', '.join(written['sheets'])}",
    ]
    if written["notes"]:
        lines.append("  notes recorded in the workbook:")
        lines.extend(f"    - {note}" for note in written["notes"])
    return "\n".join(lines)


@server.tool(
    title="List reports",
    description="Workbooks written so far, and the results still held in memory.",
)
def list_reports() -> str:
    directory = excel.REPORTS_DIR
    files = sorted(directory.glob("*.xlsx"), key=lambda p: p.stat().st_mtime, reverse=True)
    lines = [str(directory)]
    if files:
        lines.extend(
            f"  {f.name}  ({f.stat().st_size / 1024:.1f} KB)" for f in files[:25]
        )
    else:
        lines.append("  (no workbooks yet)")

    waiting = pipeline.held()
    lines.append("")
    lines.append("Results held for export:")
    if waiting:
        lines.extend(
            f"  {r.handle} — {r.result.total_rows:,} rows — {r.prompt[:60]}"
            for r in waiting
        )
    else:
        lines.append("  (none)")
    return "\n".join(lines)
