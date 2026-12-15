# _shared

`bqcore` — the BigQuery client, the Excel writer and the read-only test, used by
three of the servers in this folder.

| Module | |
| --- | --- |
| `bqcore.bq` | BigQuery and Vertex AI over their REST APIs with Application Default Credentials — no bq CLI, no client library. Queries, dry runs, dataset listing, embeddings. |
| `bqcore.excel` | A `bq.QueryResult` to a typed three-sheet workbook. |
| `bqcore.guard` | Whether a statement only reads. |

`bq` and `excel` started inside `sql-report-mcp/src/` and moved here when
`bigquery-mcp` and `excel-mcp` needed the same code. Nothing in them is specific
to one server: they read `GOOGLE_CLOUD_PROJECT` and the `REPORT_*` environment
variables and otherwise hold no state.

## Importing it

There is no install step. Put this directory on `sys.path` and import the
package — which is what each server's `src/index.py` does:

```python
HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "_shared"))

from bqcore import bq, excel, guard
```

## Why `guard` is not `pipeline._WRITES`

`sql-report-mcp` has its own write test, anchored per line, and it is fine
there: that pipeline only ever sees SQL it has already dry-run. `bigquery-mcp`
and `excel-mcp` take SQL straight from a chat message, so `guard` strips
comments and string literals before looking at keywords — `-- DROP TABLE t` has
to pass and `/* note */ DROP TABLE t` has to fail, and a per-line regex gets the
second one wrong.
