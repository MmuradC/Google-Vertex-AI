"""SQL in, an .xlsx out.

`../sql-report-mcp` reaches a workbook through a ten-stage pipeline that decides
what to measure first. This server is the last two stages on their own: give it
a query, get the file. Useful when you already know the SQL, and as the export
step for anything else in a conversation that has produced rows.

The workbook is the one `bqcore.excel` writes: integers, floats, dates and
timestamps land as real Excel types with formats sized to the values, with a
Summary sheet recording where the numbers came from and a SQL sheet carrying the
query. A spreadsheet that gets forwarded has no other way to say what it is.
"""

from __future__ import annotations

import os
import pathlib

from mcp.server.mcpserver import MCPServer
from mcp_types import ToolAnnotations

from bqcore import bq, excel, guard

OUTPUT_DIR = pathlib.Path(
    os.environ.get("EXCEL_OUTPUT_DIR", str(excel.REPORTS_DIR))
).resolve()

MAX_ROWS_CEILING = 100_000

INSTRUCTIONS = """
Turn a query into a spreadsheet.

sql_to_excel runs a read-only query and writes the workbook in one call. Pass
`notes` saying what you filtered or excluded — they are recorded on the Summary
sheet, and a report that gets forwarded should say what was left out.

rows_to_excel does the same for data you already have in hand, with no BigQuery
involved.

Aggregate in SQL. A workbook of raw rows that someone has to pivot themselves is
not a report.
""".strip()

server = MCPServer(name="excel-mcp", version="1.0.0", instructions=INSTRUCTIONS)


def _describe(written: dict) -> str:
    lines = [
        f"Wrote {written['path']}",
        f"  {written['rows']:,} rows x {written['columns']} columns, "
        f"{written['bytes'] / 1024:.1f} KB",
        f"  sheets: {', '.join(written['sheets'])}",
    ]
    if written.get("notes"):
        lines.append("  notes recorded in the workbook:")
        lines.extend(f"    - {note}" for note in written["notes"])
    return "\n".join(lines)


@server.tool(
    title="Query to workbook",
    description=(
        "Run a read-only query and write the rows to an .xlsx workbook with "
        "typed cells, a Summary sheet recording provenance, and the SQL on its "
        "own sheet. Refuses anything that writes to BigQuery."
    ),
    annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=True),
)
def sql_to_excel(
    sql: str,
    name: str | None = None,
    title: str = "",
    notes: list[str] | None = None,
    max_rows: int = 5000,
    sheet_name: str = "Report",
    overwrite: bool = False,
) -> str:
    guard.require_read_only(sql)

    scanned = bq.dry_run(sql)
    if scanned > bq.MAX_BYTES_BILLED:
        raise ValueError(
            f"query would scan {scanned / 1024**3:.1f} GiB, over the "
            f"{bq.MAX_BYTES_BILLED / 1024**3:.1f} GiB ceiling."
        )

    result = bq.query(sql, max_rows=min(max_rows, MAX_ROWS_CEILING))
    if not result.columns:
        raise ValueError("the query returned no columns — nothing to write")

    written = excel.write(
        prompt=title or name or "query export",
        sql=sql,
        result=result,
        name=name,
        sheet_name=sheet_name,
        notes=notes,
        output_dir=str(OUTPUT_DIR),
        overwrite=overwrite,
    )
    return f"{_describe(written)}\n  scanned {scanned / 1024**2:.1f} MiB"


@server.tool(
    title="Rows to workbook",
    description=(
        "Write data you already have to an .xlsx workbook. `columns` are "
        "{name, type} where type is one of STRING, INTEGER, FLOAT, DATE, "
        "TIMESTAMP, BOOLEAN; `rows` are lists of values in that column order. "
        "No BigQuery involved."
    ),
    annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False),
)
def rows_to_excel(
    columns: list[dict],
    rows: list[list],
    name: str | None = None,
    title: str = "",
    notes: list[str] | None = None,
    sheet_name: str = "Report",
    overwrite: bool = False,
) -> str:
    if not columns:
        raise ValueError("columns is empty — nothing to write")

    fields = []
    for column in columns:
        if not isinstance(column, dict) or "name" not in column:
            raise ValueError(f"each column needs a name: {column!r}")
        fields.append({"name": str(column["name"]), "type": str(column.get("type", "STRING")).upper()})

    names = [f["name"] for f in fields]
    packed = []
    for index, row in enumerate(rows):
        if len(row) != len(names):
            raise ValueError(
                f"row {index} has {len(row)} values but there are {len(names)} columns"
            )
        packed.append(dict(zip(names, row)))

    # excel.write takes a QueryResult; building one keeps the typing, the
    # column sizing and the Summary sheet identical to the BigQuery path.
    result = bq.QueryResult(columns=fields, rows=packed, total_rows=len(packed))
    written = excel.write(
        prompt=title or name or "data export",
        sql="-- rows supplied directly, no query was run",
        result=result,
        name=name,
        sheet_name=sheet_name,
        notes=notes,
        output_dir=str(OUTPUT_DIR),
        overwrite=overwrite,
    )
    return _describe(written)


@server.tool(
    title="List workbooks",
    description="The .xlsx files written so far, newest first.",
    annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
)
def list_workbooks() -> str:
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    files = sorted(OUTPUT_DIR.glob("*.xlsx"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not files:
        return f"No workbooks in {OUTPUT_DIR}."
    lines = [str(OUTPUT_DIR)]
    lines.extend(f"  {f.name}  ({f.stat().st_size / 1024:.1f} KB)" for f in files[:50])
    return "\n".join(lines)


@server.tool(
    title="Read a workbook",
    description=(
        "Read a workbook back — the first rows of every sheet. Use it to check "
        "what actually landed rather than assuming."
    ),
    annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
)
def read_workbook(name: str, limit: int = 25) -> str:
    from openpyxl import load_workbook

    candidate = (OUTPUT_DIR / name).resolve()
    if not candidate.is_relative_to(OUTPUT_DIR) or candidate.suffix.lower() != ".xlsx":
        raise ValueError("name must be an .xlsx file in the output directory")
    if not candidate.is_file():
        raise ValueError(f"no workbook {name} in {OUTPUT_DIR}")

    book = load_workbook(candidate, read_only=True, data_only=True)
    try:
        blocks = [str(candidate)]
        for sheet_name in book.sheetnames:
            sheet = book[sheet_name]
            rows = []
            for index, row in enumerate(sheet.iter_rows(values_only=True)):
                if index >= limit:
                    rows.append(["..."])
                    break
                rows.append(["" if v is None else str(v) for v in row])
            blocks.append(f"\n[{sheet_name}]")
            blocks.extend("  " + " | ".join(cell[:40] for cell in row) for row in rows)
        return "\n".join(blocks)
    finally:
        book.close()
