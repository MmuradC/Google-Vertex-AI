# excel-mcp

SQL in, an `.xlsx` out.

[`../sql-report-mcp`](../sql-report-mcp) reaches a workbook through a ten-stage
pipeline that decides what to measure first. This server is the last two stages
on their own: give it a query, get the file. Useful when you already know the
SQL, and as the export step for anything else in a conversation that has
produced rows.

## Tools

| Tool | |
| --- | --- |
| `sql_to_excel` | Run a read-only query and write the workbook in one call |
| `rows_to_excel` | Same workbook from data you already have — no BigQuery involved |
| `list_workbooks` | What has been written so far |
| `read_workbook` | Read one back, the first rows of every sheet |

## The workbook

Three sheets, because a spreadsheet that gets forwarded has no other way to say
where its numbers came from.

- **Report** — the data, typed. Integers, floats, dates and timestamps are real
  Excel types with number formats sized to the values actually in the column,
  not strings. Frozen header, autofilter, sensible widths.
- **Summary** — the prompt, the source, the job id, bytes scanned, when it ran,
  and the `notes` you passed.
- **SQL** — the query, so the report can be reproduced or argued with.

That writer is [`../_shared/bqcore/excel.py`](../_shared/bqcore/excel.py), shared
with `sql-report-mcp`, so a workbook from either server is the same workbook.

`rows_to_excel` builds a `bq.QueryResult` from what you hand it and goes through
the same writer — which is why it gets the same typing and the same Summary
sheet without a query ever running.

## Install

No install of its own. It runs on `../sql-report-mcp/.venv` and imports
[`../_shared/bqcore`](../_shared).

```bash
../sql-report-mcp/.venv/bin/python src/index.py
```

Only `sql_to_excel` touches BigQuery, so `rows_to_excel` works with no Google
credentials at all.

## Configuration

| Variable | Default | |
| --- | --- | --- |
| `EXCEL_OUTPUT_DIR` | `../sql-report-mcp/reports` | Where workbooks are written |
| `GOOGLE_CLOUD_PROJECT` | **required** | Project `sql_to_excel` queries |
| `REPORT_MAX_BYTES_BILLED` | 20 GiB | Ceiling on the query behind a workbook |

`read_workbook` resolves the name inside the output directory and refuses
anything that escapes it or is not an `.xlsx`.
