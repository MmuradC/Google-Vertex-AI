"""Stage 10: the workbook.

Three sheets. `Report` is the data, typed so Excel treats numbers as numbers and
timestamps as timestamps. `Summary` records where the numbers came from — the
prompt, the query, the job, the scan — and profiles what actually landed.
`SQL` holds the query on its own, readable, so the report can be reproduced or
argued with.

The provenance is not decoration. A spreadsheet that has been mailed on has no
other way to say which prompt produced it or which day it covers.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import pathlib
import re
import unicodedata

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from . import bq

# Deliberately not derived from `__file__`. This module used to live inside
# sql-report-mcp/src/, where `parent.parent / "reports"` was that server's own
# reports folder; moving it here silently pointed every server at
# servers/_shared/reports instead. A shared module has no business guessing an
# output directory from where its own source happens to sit — each server sets
# REPORT_OUTPUT_DIR in its entry point, or passes `output_dir` to write().
REPORTS_DIR = pathlib.Path(os.environ.get("REPORT_OUTPUT_DIR", "reports")).resolve()

# Excel's hard ceiling is 1,048,576 rows including the header.
SHEET_ROW_LIMIT = 1_048_575

_HEADER_FILL = PatternFill("solid", fgColor="1F3864")
_HEADER_FONT = Font(bold=True, color="FFFFFF")
_LABEL_FONT = Font(bold=True)
_TITLE_FONT = Font(bold=True, size=13)
_MONO = Font(name="Consolas", size=10)

_INT_TYPES = {"INTEGER", "INT64"}
_FLOAT_TYPES = {"FLOAT", "FLOAT64", "NUMERIC", "BIGNUMERIC", "DECIMAL"}
_TIME_TYPES = {"TIMESTAMP", "DATETIME"}

_FORMATS = {
    "INT64": "#,##0",
    "INTEGER": "#,##0",
    "FLOAT64": "#,##0.00",
    "FLOAT": "#,##0.00",
    "NUMERIC": "#,##0.00",
    "BIGNUMERIC": "#,##0.00",
    "DECIMAL": "#,##0.00",
    "DATE": "yyyy-mm-dd",
    "DATETIME": "yyyy-mm-dd hh:mm:ss",
    "TIMESTAMP": "yyyy-mm-dd hh:mm:ss",
}

# openpyxl refuses control characters, and a stray one in a source string would
# otherwise fail the whole export at the last step.
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def safe_name(text: str, fallback: str = "report") -> str:
    """A file name stem: ASCII, no separators, not empty."""
    folded = unicodedata.normalize("NFKD", text)
    folded = "".join(c for c in folded if not unicodedata.combining(c))
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", folded).strip("_").lower()
    return (cleaned or fallback)[:60]


def _sheet_title(text: str) -> str:
    """Excel forbids []:*?/\\ in sheet names and caps them at 31 characters."""
    return re.sub(r"[\[\]:*?/\\]", "-", text)[:31] or "Sheet"


def _cell_value(value, field_type: str):
    """Convert one decoded BigQuery value into something Excel can hold."""
    if value is None:
        return None
    if isinstance(value, (list, dict)):
        return _CONTROL.sub("", json.dumps(value, ensure_ascii=False, default=str))
    if field_type == "TIMESTAMP":
        # bq.py hands timestamps back as epoch seconds. Excel has no concept of
        # a time zone, so store UTC and say so in the summary.
        return dt.datetime.fromtimestamp(float(value), dt.timezone.utc).replace(tzinfo=None)
    if field_type == "DATE" and isinstance(value, str):
        try:
            return dt.date.fromisoformat(value)
        except ValueError:
            return value
    if field_type == "DATETIME" and isinstance(value, str):
        try:
            return dt.datetime.fromisoformat(value)
        except ValueError:
            return value
    if isinstance(value, str):
        return _CONTROL.sub("", value)
    return value


def _float_format(values) -> str:
    """Enough decimal places to keep the small values legible.

    A fixed two decimals is right for latency in milliseconds and wrong for a
    volume in TB, where every row of a real column reads 0.00. Size the format
    to the smallest number actually present, capped so a single tiny outlier
    cannot push the whole column into unreadable precision.
    """
    magnitudes = [abs(float(v)) for v in values if v is not None and float(v) != 0.0]
    if not magnitudes:
        return "#,##0.00"
    smallest = min(magnitudes)
    if smallest >= 1:
        return "#,##0.00"
    decimals = min(6, 2 + int(math.ceil(-math.log10(smallest))))
    return "#,##0." + "0" * decimals


def _autofit(sheet, widths: dict[int, int], *, low: int = 9, high: int = 52) -> None:
    for index, width in widths.items():
        sheet.column_dimensions[get_column_letter(index)].width = max(low, min(high, width))


# ---------------------------------------------------------------------------
# Sheets
# ---------------------------------------------------------------------------


def _write_data(sheet, result: bq.QueryResult) -> int:
    columns = result.columns
    sheet.append([c["name"] for c in columns])
    for cell in sheet[1]:
        cell.fill = _HEADER_FILL
        cell.font = _HEADER_FONT
        cell.alignment = Alignment(horizontal="center", vertical="center")

    widths = {i: len(c["name"]) + 4 for i, c in enumerate(columns, start=1)}
    written = 0

    for row in result.rows[:SHEET_ROW_LIMIT]:
        sheet.append(
            [_cell_value(row.get(c["name"]), c["type"]) for c in columns]
        )
        written += 1
        # Sampling widths off the first rows is enough; every row would mean a
        # second pass over a result set that can run to five figures.
        if written <= 200:
            for index, column in enumerate(columns, start=1):
                value = row.get(column["name"])
                if value is not None:
                    widths[index] = max(widths[index], len(str(value)) + 2)

    for index, column in enumerate(columns, start=1):
        number_format = _FORMATS.get(column["type"])
        if not number_format:
            continue
        if column["type"] in _FLOAT_TYPES:
            number_format = _float_format(
                [r.get(column["name"]) for r in result.rows[:SHEET_ROW_LIMIT]]
            )
        letter = get_column_letter(index)
        for cell in sheet[letter][1:]:
            cell.number_format = number_format

    _autofit(sheet, widths)
    sheet.freeze_panes = "A2"
    if written and columns:
        sheet.auto_filter.ref = f"A1:{get_column_letter(len(columns))}{written + 1}"
    return written


def _profile_rows(result: bq.QueryResult) -> list[list]:
    """Per-column stats over the rows that were actually written. Computed here
    rather than queried again, so the summary describes this sheet exactly."""
    stats = []
    for column in result.columns:
        name, field_type = column["name"], column["type"]
        values = [r.get(name) for r in result.rows]
        present = [v for v in values if v is not None]
        entry = [name, field_type, len(values) - len(present)]

        if field_type in _INT_TYPES | _FLOAT_TYPES and present:
            numbers = [float(v) for v in present]
            entry += [
                min(numbers),
                max(numbers),
                round(sum(numbers) / len(numbers), 4),
                len({*numbers}),
            ]
        elif present:
            hashable = [v for v in present if isinstance(v, (str, int, float, bool))]
            entry += ["", "", "", len(set(hashable)) if hashable else ""]
        else:
            entry += ["", "", "", 0]
        stats.append(entry)
    return stats


def _write_summary(sheet, *, prompt, sql, result, written, tables, notes) -> None:
    sheet.append(["Report"])
    sheet["A1"].font = _TITLE_FONT

    scanned = result.bytes_processed
    facts = [
        ("Prompt", prompt),
        ("Generated", dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S %Z")),
        ("Rows in this workbook", written),
        (
            "Rows returned by the query",
            f"{result.total_rows:,}"
            + (" (truncated to fit)" if result.total_rows > written else ""),
        ),
        ("Columns", len(result.columns)),
        ("Source tables", ", ".join(tables) if tables else "see the SQL sheet"),
        ("BigQuery project", bq.PROJECT),
        ("Data scanned", f"{scanned / 1024**2:.1f} MiB" if scanned else "0 (cached)"),
        ("Served from cache", "yes" if result.cache_hit else "no"),
        ("Job id", result.job_id),
        ("Timestamps", "stored as UTC — Excel cells carry no time zone"),
    ]
    for label, value in facts:
        sheet.append([label, value])
        sheet.cell(row=sheet.max_row, column=1).font = _LABEL_FONT

    if notes:
        sheet.append([])
        sheet.append(["Notes"])
        sheet.cell(row=sheet.max_row, column=1).font = _TITLE_FONT
        for note in notes:
            sheet.append(["", note])

    sheet.append([])
    sheet.append(["Column profile"])
    sheet.cell(row=sheet.max_row, column=1).font = _TITLE_FONT

    header_row = sheet.max_row + 1
    sheet.append(["Column", "Type", "Nulls", "Min", "Max", "Mean", "Distinct"])
    for cell in sheet[header_row]:
        if cell.value:
            cell.fill = _HEADER_FILL
            cell.font = _HEADER_FONT

    for row in _profile_rows(result):
        sheet.append(row)

    _autofit(sheet, {1: 26, 2: 62, 3: 12, 4: 16, 5: 16, 6: 16, 7: 12}, low=10, high=90)
    for row in sheet.iter_rows(min_col=2, max_col=2):
        for cell in row:
            cell.alignment = Alignment(vertical="top", wrap_text=True)


def _write_sql(sheet, sql: str) -> None:
    sheet.append(["Query"])
    sheet["A1"].font = _TITLE_FONT
    sheet.append([])
    for line in sql.strip().splitlines() or [sql]:
        sheet.append([line])
        sheet.cell(row=sheet.max_row, column=1).font = _MONO
    _autofit(sheet, {1: 120}, high=140)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def write(
    *,
    prompt: str,
    sql: str,
    result: bq.QueryResult,
    name: str | None = None,
    sheet_name: str = "Report",
    tables: list[str] | None = None,
    notes: list[str] | None = None,
    output_dir: str | None = None,
    overwrite: bool = False,
) -> dict:
    """Write the workbook and report what went into it."""
    directory = pathlib.Path(output_dir) if output_dir else REPORTS_DIR
    directory.mkdir(parents=True, exist_ok=True)

    stem = safe_name(name or prompt)
    path = directory / f"{stem}.xlsx"
    if path.exists() and not overwrite:
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        path = directory / f"{stem}-{stamp}.xlsx"

    workbook = Workbook()
    data_sheet = workbook.active
    data_sheet.title = _sheet_title(sheet_name)
    written = _write_data(data_sheet, result)

    carried = list(notes or [])
    if result.total_rows > written:
        carried.append(
            f"Only {written:,} of {result.total_rows:,} rows are here. Raise max_rows, "
            f"or aggregate further before exporting."
        )
    if not written:
        carried.append(
            "The query returned no rows. Check the filters against the values in "
            "inspect_tables before treating this as a real answer."
        )

    _write_summary(
        workbook.create_sheet(_sheet_title("Summary")),
        prompt=prompt,
        sql=sql,
        result=result,
        written=written,
        tables=tables,
        notes=carried,
    )
    _write_sql(workbook.create_sheet(_sheet_title("SQL")), sql)

    workbook.save(path)
    return {
        "path": str(path),
        "rows": written,
        "columns": len(result.columns),
        "bytes": path.stat().st_size,
        "sheets": [s.title for s in workbook.worksheets],
        "notes": carried,
    }
