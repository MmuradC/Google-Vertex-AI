# bigquery-mcp

Direct BigQuery access as MCP tools: browse the schema, price a query, run a
read, and build the sample warehouse.

Where [`../sql-report-mcp`](../sql-report-mcp) is a guided pipeline that walks a
model from a plain-language request to a finished workbook, this is the plain
door. The tools map one-to-one onto BigQuery operations and hold no state
between calls, which is what you want when the model already knows what it is
looking for.

## Tools

| Tool | |
| --- | --- |
| `list_datasets` | Every dataset in the project |
| `list_tables` | Tables and views in a dataset — row counts, sizes, kind |
| `describe_table` | Columns, types, nullability, partition and cluster keys |
| `dry_run` | Bytes a query would scan, without running it |
| `run_query` | Run a read and return the rows |
| `list_saved_queries` | The eight analytical queries shipped with the 5G warehouse |
| `get_saved_query` | One of them, as SQL, ready to run or edit |
| `run_warehouse_script` | Build the sample warehouse — **this writes** |

## Reads and writes are different doors

`run_query` only reads. The check strips comments and string literals first,
then looks at the first keyword of every `;`-separated statement, so
`-- DROP TABLE t` in a comment is fine and `/* note */ DROP TABLE t` is not.
Every query is dry-run before it executes, and one that would scan more than
`REPORT_MAX_BYTES_BILLED` (20 GiB) is refused rather than run.

Writing is `run_warehouse_script`, and it does not take SQL. It takes a name
from a fixed list of three files in [`../../warehouse`](../../warehouse), so the
caller chooses *which* script rather than *what it does*. The tool is annotated
`destructive_hint`, which is what lets a client stop and ask the user first —
worth knowing, because `02_seed.sql` truncates before it loads.

## Install

No install of its own. It runs on `../sql-report-mcp/.venv` and imports
[`../_shared/bqcore`](../_shared), which holds the BigQuery REST client both
servers use.

```bash
../sql-report-mcp/.venv/bin/python src/index.py
```

Needs `gcloud auth application-default login` and read access to the datasets
you point it at.

## Configuration

Reads the same environment as the rest of `bqcore`:

| Variable | Default | |
| --- | --- | --- |
| `GOOGLE_CLOUD_PROJECT` | **required** | The project every tool reads |
| `REPORT_MAX_BYTES_BILLED` | 20 GiB | Ceiling on any single query |
