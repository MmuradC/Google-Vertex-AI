#!/usr/bin/env python3
"""Run a .sql file against BigQuery and print the result.

Uses the REST API with Application Default Credentials, so no bq CLI needed.
SQL files in this directory use ``YOUR_PROJECT_ID`` as a project placeholder;
it is replaced with ``GOOGLE_CLOUD_PROJECT`` or ``--project`` before submission.

    GOOGLE_CLOUD_PROJECT=my-project ./run_sql.py 01_schema.sql
    GOOGLE_CLOUD_PROJECT=my-project ./run_sql.py 03_queries.sql --statement 2
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import time
import urllib.error
import urllib.request

import google.auth
from google.auth.transport.requests import Request

PROJECT_PLACEHOLDER = "YOUR_PROJECT_ID"


def token() -> str:
    credentials, _ = google.auth.default(
        scopes=["https://www.googleapis.com/auth/cloud-platform"]
    )
    credentials.refresh(Request())
    return credentials.token


def resolve_project(explicit: str | None = None) -> str:
    project = (explicit or os.environ.get("GOOGLE_CLOUD_PROJECT", "")).strip()
    if not project:
        raise ValueError(
            "set GOOGLE_CLOUD_PROJECT or pass --project with your Google Cloud project id"
        )
    return project


def render_sql(sql: str, project: str) -> str:
    """Substitute the project placeholder used by the warehouse SQL files."""
    if not project or not project.strip():
        raise ValueError("a Google Cloud project id is required")
    return sql.replace(PROJECT_PLACEHOLDER, project.strip())


def api_url(project: str, path: str) -> str:
    return f"https://bigquery.googleapis.com/bigquery/v2/projects/{project}{path}"


def api(project: str, path: str, payload: dict, bearer: str) -> dict:
    request = urllib.request.Request(
        api_url(project, path),
        data=json.dumps(payload).encode(),
        headers={
            "Authorization": f"Bearer {bearer}",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            return json.load(response)
    except urllib.error.HTTPError as err:
        raise SystemExit(f"HTTP {err.code}: {err.read().decode()[:1500]}")


def run(sql: str, bearer: str, max_rows: int, project: str) -> dict:
    """Submit a query job and wait for it. Multi-statement scripts are fine."""
    job = api(
        project,
        "/jobs",
        {"configuration": {"query": {"query": sql, "useLegacySql": False}}},
        bearer,
    )
    job_id = job["jobReference"]["jobId"]
    location = job["jobReference"].get("location", "US")

    while True:
        try:
            status = json.load(
                urllib.request.urlopen(
                    urllib.request.Request(
                        api_url(
                            project,
                            f"/queries/{job_id}?location={location}&maxResults={max_rows}&timeoutMs=60000",
                        ),
                        headers={"Authorization": f"Bearer {bearer}"},
                    ),
                    timeout=300,
                )
            )
        except urllib.error.HTTPError as err:
            # A failed job reports its reason here rather than at submit time.
            body = json.loads(err.read().decode() or "{}")
            message = body.get("error", {}).get("message", f"HTTP {err.code}")
            raise SystemExit(f"query failed: {message}")
        if status.get("jobComplete"):
            return status
        time.sleep(2)


def show(result: dict, max_rows: int) -> None:
    if "errors" in result:
        raise SystemExit("query failed:\n" + json.dumps(result["errors"], indent=2))

    scanned = int(result.get("totalBytesProcessed", 0))
    print(f"scanned {scanned / 1e6:.1f} MB", end="")
    if "numDmlAffectedRows" in result:
        print(f" · {int(result['numDmlAffectedRows']):,} rows affected", end="")
    print()

    fields = [f["name"] for f in result.get("schema", {}).get("fields", [])]
    rows = result.get("rows", [])
    if not fields or not rows:
        return

    table = [fields] + [
        ["" if c["v"] is None else str(c["v"]) for c in r["f"]] for r in rows[:max_rows]
    ]
    widths = [min(max(len(r[i]) for r in table), 34) for i in range(len(fields))]
    line = "  ".join("-" * w for w in widths)
    for i, row in enumerate(table):
        print("  ".join(c[:34].ljust(w) for c, w in zip(row, widths)))
        if i == 0:
            print(line)

    total = int(result.get("totalRows", len(rows)))
    if total > max_rows:
        print(f"... {total:,} rows total")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("file", help="Path to a .sql file.")
    parser.add_argument(
        "--statement",
        type=int,
        help="Run only the Nth statement (1-based), splitting the file on ';' at line ends.",
    )
    parser.add_argument("--max-rows", type=int, default=25)
    parser.add_argument(
        "--project",
        default=None,
        help="Google Cloud project id (default: GOOGLE_CLOUD_PROJECT).",
    )
    args = parser.parse_args()
    if args.max_rows < 1:
        parser.error("--max-rows must be positive")
    try:
        project = resolve_project(args.project)
    except ValueError as error:
        parser.error(str(error))

    sql = render_sql(pathlib.Path(args.file).read_text(), project)

    if args.statement:
        parts = [p.strip() for p in sql.split(";\n") if p.strip() and not p.strip().startswith("--\n")]
        statements = [p for p in parts if any(
            line.strip() and not line.strip().startswith("--") for line in p.splitlines()
        )]
        if not 1 <= args.statement <= len(statements):
            raise SystemExit(f"file has {len(statements)} statements")
        sql = statements[args.statement - 1]
        print(f"--- statement {args.statement} of {len(statements)} ---")

    show(run(sql, token(), args.max_rows, project), args.max_rows)
    return 0


if __name__ == "__main__":
    sys.exit(main())
