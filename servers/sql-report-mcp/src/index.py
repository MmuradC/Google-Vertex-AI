#!/usr/bin/env python3
"""Stdio entry point — the client spawns this as a child process.

    python src/index.py

Nothing may be written to stdout except MCP frames, so anything this server
wants to say goes to stderr.
"""

import os
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent

# bqcore.excel no longer derives this from its own location, so the server that
# owns the folder names it.
os.environ.setdefault("REPORT_OUTPUT_DIR", str(HERE.parent / "reports"))

sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "_shared"))

from bqcore import bq  # noqa: E402  (path has to be set first)
from server import server  # noqa: E402


def main() -> int:
    print(f"sql-report-mcp on stdio (project {bq.PROJECT})", file=sys.stderr)
    server.run(transport="stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
