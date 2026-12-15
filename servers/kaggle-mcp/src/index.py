#!/usr/bin/env python3
"""Stdio entry point — the client spawns this as a child process.

    python src/index.py

Nothing may be written to stdout except MCP frames, so anything this server
wants to say goes to stderr.
"""

import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from server import DOWNLOAD_ROOT, MAX_MB, _credentials, server  # noqa: E402


def main() -> int:
    auth = "credentials found" if _credentials() else "no credentials — search only"
    print(
        f"kaggle-mcp on stdio ({auth}; downloads to {DOWNLOAD_ROOT}, "
        f"ceiling {MAX_MB:.0f} MB)",
        file=sys.stderr,
    )
    server.run(transport="stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
