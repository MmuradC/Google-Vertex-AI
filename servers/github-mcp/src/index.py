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

from server import CLONE_ROOT, MAX_CLONE_MB, server  # noqa: E402


def main() -> int:
    print(
        f"github-mcp on stdio (clones to {CLONE_ROOT}, ceiling {MAX_CLONE_MB:.0f} MB)",
        file=sys.stderr,
    )
    server.run(transport="stdio")
    return 0


if __name__ == "__main__":
    sys.exit(main())
