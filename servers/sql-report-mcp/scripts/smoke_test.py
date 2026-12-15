#!/usr/bin/env python3
"""Drive the whole pipeline over a real MCP stdio session against live BigQuery.

    .venv/bin/python scripts/smoke_test.py

Spawns the server the way a client would, walks stages 1 to 10 on a real prompt,
and checks the workbook that comes out. Exits non-zero on the first failure.
Pass --keep-index to skip the rebuild, which is the slow step.
"""

from __future__ import annotations

import asyncio
import os
import pathlib
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = pathlib.Path(__file__).resolve().parent.parent
PROJECT = os.environ.get("GOOGLE_CLOUD_PROJECT", "").strip()
PROMPT = "average latency and total traffic by region and slice over the last 30 days"

# The report the model is expected to arrive at, written out here so the test
# exercises the server rather than a language model's SQL on the day.
REPORT_SQL = f"""
SELECT c.region_nm                                          AS region,
       s.slice_type                                         AS slice,
       COUNT(*)                                             AS sessions,
       ROUND(AVG(p.dl_latency_ms), 2)                       AS avg_latency_ms,
       APPROX_QUANTILES(p.dl_latency_ms, 100)[OFFSET(95)]   AS p95_latency_ms,
       ROUND(SUM(p.dl_bytes + p.ul_bytes) / POW(1024, 4), 4) AS total_tb,
       ROUND(SAFE_DIVIDE(SUM(p.handover_failures),
                         SUM(p.handover_attempts)) * 100, 3) AS handover_fail_pct,
       COUNTIF(p.release_cause != 'NORMAL_RELEASE')          AS failed_sessions
  FROM `{PROJECT}.core_5g.pdu_session_records` p
  JOIN `{PROJECT}.ran.gnodeb_cells`   c USING (gnb_id)
  JOIN `{PROJECT}.ref.network_slices` s USING (slice_sst)
 WHERE p.setup_ts >= TIMESTAMP(DATE_SUB(CURRENT_DATE(), INTERVAL 30 DAY))
   AND c.cell_status != 'DECOMMISSIONED'
 GROUP BY region, slice
 ORDER BY region, slice
""".strip()

failures: list[str] = []
step = 0


def check(label: str, condition: bool, detail: str = "") -> None:
    global step
    step += 1
    mark = "ok  " if condition else "FAIL"
    print(f"  [{step:2}] {mark} {label}")
    if not condition:
        failures.append(f"{label}: {detail}")
        if detail:
            print(f"           {detail}")


def text_of(result) -> str:
    parts = []
    for block in result.content:
        if getattr(block, "type", None) == "text":
            parts.append(block.text)
    return "\n".join(parts)


async def call(session: ClientSession, tool: str, /, **arguments) -> str:
    """Positional-only, so a tool argument called `name` or `session` reaches
    the tool instead of colliding with this signature."""
    result = await session.call_tool(tool, arguments or None, read_timeout_seconds=900)
    body = text_of(result)
    if getattr(result, "is_error", False):
        raise AssertionError(f"{tool} returned an error:\n{body}")
    return body


async def main() -> int:
    if not PROJECT:
        print("GOOGLE_CLOUD_PROJECT is not set.", file=sys.stderr)
        return 1
    keep_index = "--keep-index" in sys.argv

    parameters = StdioServerParameters(
        command=sys.executable,
        args=[str(ROOT / "src" / "index.py")],
        cwd=str(ROOT),
    )

    async with stdio_client(parameters) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            check(
                "server initializes",
                init.server_info.name == "sql-report-mcp",
                f"got {init.server_info.name!r}",
            )
            check(
                "instructions describe the pipeline",
                "start_report" in (init.instructions or ""),
                "instructions do not name the entry point",
            )

            tools = {t.name for t in (await session.list_tools()).tools}
            expected = {
                "start_report", "search_schema", "build_schema_index",
                "schema_index_status", "inspect_tables", "profile_columns",
                "cleaning_plan", "run_report_query", "export_excel", "list_reports",
            }
            check(
                "all ten tools are exposed",
                tools == expected,
                f"missing {expected - tools}, extra {tools - expected}",
            )

            # --- stage 4: the index -------------------------------------
            if not keep_index:
                built = await call(session, "build_schema_index")
                check("build_schema_index indexes the warehouse", "Indexed" in built, built)

            status = await call(session, "schema_index_status")
            check("schema_index_status reports a live index", "tables" in status, status)

            # --- stages 1-4: understanding and retrieval -----------------
            started = await call(session, "start_report", prompt=PROMPT)
            check(
                "start_report reads the Turkish time window",
                "last 30 days" in started,
                started[:400],
            )
            check(
                "start_report reads the aggregations",
                "AVG(x)" in started and "SUM(x)" in started,
                started[:400],
            )
            check(
                "start_report retrieves the fact table",
                "core_5g.pdu_session_records" in started,
                started[:600],
            )

            # --- stages 5-6: schema inspection --------------------------
            inspected = await call(
                session,
                "inspect_tables",
                tables=["core_5g.pdu_session_records", "ran.gnodeb_cells", "ref.network_slices"],
            )
            check(
                "inspect_tables shows real column values",
                "NORMAL_RELEASE" in inspected and "Marmara" in inspected,
                "domain values missing — a WHERE clause would be guesswork",
            )
            check(
                "inspect_tables flags the partition key",
                "partitioned by setup_ts" in inspected,
                inspected[:400],
            )
            check(
                "inspect_tables proposes join keys",
                "gnb_id" in inspected and "SHARED COLUMNS" in inspected,
                "no join hints",
            )

            # --- stage 7: feature selection -----------------------------
            profiled = await call(
                session,
                "profile_columns",
                table="core_5g.pdu_session_records",
                columns=["dl_latency_ms", "handover_failures", "release_cause"],
            )
            check(
                "profile_columns returns quartiles and a verdict",
                "median" in profiled and "keep" in profiled,
                profiled[:400],
            )

            # --- stage 8: cleaning --------------------------------------
            cleaning = await call(session, "cleaning_plan", table="ran.gnodeb_cells")
            check(
                "cleaning_plan catches the decommissioned cells",
                "DECOMMISSIONED" in cleaning,
                cleaning[:400],
            )

            # --- stage 9: running ---------------------------------------
            ran = await call(session, "run_report_query", prompt=PROMPT, sql=REPORT_SQL)
            check("run_report_query returns a handle", "handle: report_" in ran, ran[:400])
            check("run_report_query previews rows", "preview:" in ran, ran[:400])
            handle = ran.split("handle: ", 1)[1].split("\n", 1)[0].strip()

            refused = await session.call_tool(
                "run_report_query",
                {
                    "prompt": "drop it",
                    "sql": "DELETE FROM `{PROJECT}.ref.network_slices` WHERE TRUE",
                },
                read_timeout_seconds=120,
            )
            check(
                "run_report_query refuses to write",
                bool(getattr(refused, "is_error", False)),
                "a DELETE was accepted",
            )

            # --- stage 10: the workbook ---------------------------------
            exported = await call(
                session,
                "export_excel",
                handle=handle,
                name="smoke_5g_regional_kpi",
                sheet_name="Regional KPI",
                tables=["core_5g.pdu_session_records", "ran.gnodeb_cells", "ref.network_slices"],
                notes=["Excludes DECOMMISSIONED cells.", "Last 30 days by setup_ts."],
                overwrite=True,
            )
            check("export_excel writes a workbook", ".xlsx" in exported, exported[:400])

            path = pathlib.Path(exported.split("Wrote ", 1)[1].split("\n", 1)[0].strip())
            check("workbook exists on disk", path.is_file(), str(path))

            listed = await call(session, "list_reports")
            check("list_reports finds it", path.name in listed, listed[:400])

    # --- the workbook itself, opened fresh ---------------------------
    if path.is_file():
        from openpyxl import load_workbook

        book = load_workbook(path)
        check(
            "workbook has all three sheets",
            book.sheetnames == ["Regional KPI", "Summary", "SQL"],
            str(book.sheetnames),
        )

        data = book["Regional KPI"]
        check("data sheet has rows", data.max_row > 1, f"max_row={data.max_row}")
        check("data sheet has a filter and frozen header",
              bool(data.auto_filter.ref) and data.freeze_panes == "A2",
              f"filter={data.auto_filter.ref} freeze={data.freeze_panes}")

        types = [c.value for c in data[2]]
        check(
            "numbers are stored as numbers, not text",
            all(isinstance(v, (int, float)) for v in types[2:]),
            f"row 2 = {types}",
        )

        summary = {
            row[0]: row[1]
            for row in book["Summary"].iter_rows(values_only=True)
            if row and row[0]
        }
        check("summary records the prompt", summary.get("Prompt") == PROMPT, str(summary.get("Prompt")))
        check("summary records the job id", str(summary.get("Job id", "")).startswith("job_"),
              str(summary.get("Job id")))

        sql_text = "\n".join(
            str(r[0]) for r in book["SQL"].iter_rows(values_only=True) if r[0]
        )
        check("SQL sheet carries the query", "pdu_session_records" in sql_text, sql_text[:200])

    print()
    if failures:
        print(f"{len(failures)} of {step} checks failed:")
        for failure in failures:
            print(f"  - {failure}")
        return 1
    print(f"all {step} checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
