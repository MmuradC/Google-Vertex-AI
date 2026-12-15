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
os.environ.setdefault("EXCEL_OUTPUT_DIR", str(HERE.parent / "reports"))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "_shared"))

from server import OUTPUT_DIR, server  # noqa: E402  (path has to be set first)


def main() -> int:
    print(f"excel-mcp on stdio (writing to {OUTPUT_DIR})", file=sys.stderr)
    server.run(transport="stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
