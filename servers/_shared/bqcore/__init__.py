"""BigQuery access and Excel writing, shared by the servers in `../`.

`bq` talks to BigQuery and Vertex AI over their REST APIs with Application
Default Credentials — no bq CLI, no client library. `excel` turns a
`bq.QueryResult` into a typed workbook. `guard` decides whether a statement
only reads.

Both started inside `sql-report-mcp/src/` and moved here when `bigquery-mcp` and
`excel-mcp` needed the same code. Nothing about them is specific to any one
server: they read `GOOGLE_CLOUD_PROJECT` and the `REPORT_*` environment
variables and otherwise hold no state.

To import them, put `servers/_shared` on `sys.path` and then:

    from bqcore import bq, excel
"""

from . import bq, excel, guard  # noqa: F401

__all__ = ["bq", "excel", "guard"]
