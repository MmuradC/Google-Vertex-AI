#!/usr/bin/env python3
"""Streamable HTTP entry point, for clients that want a URL rather than a command.

    python src/http_server.py

Listens on http://127.0.0.1:8766/mcp by default. Configure with
REPORT_HTTP_HOST, REPORT_HTTP_PORT, REPORT_HTTP_PATH, REPORT_ALLOWED_HOSTS and
REPORT_ALLOWED_ORIGINS.

It binds to loopback, and refuses requests whose Host or Origin is not in the
allow-list. Binding to localhost alone is not protection: any page in the
browser can post to 127.0.0.1, and this server will read whatever the invoking
Google credentials can reach.

Not named http.py: `src/` goes on sys.path ahead of the standard library, so a
module here called `http` is the one Starlette gets when it imports `http`, and
the server dies on an import cycle before it serves anything.
"""

import os
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
os.environ.setdefault("REPORT_OUTPUT_DIR", str(HERE.parent / "reports"))
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parents[1] / "_shared"))

import uvicorn  # noqa: E402
from mcp.server.transport_security import TransportSecuritySettings  # noqa: E402
from starlette.middleware.cors import CORSMiddleware  # noqa: E402

from bqcore import bq  # noqa: E402  (path has to be set first)
from server import server  # noqa: E402

HOST = os.environ.get("REPORT_HTTP_HOST", "127.0.0.1")
PORT = int(os.environ.get("REPORT_HTTP_PORT", "8766"))
PATH = os.environ.get("REPORT_HTTP_PATH", "/mcp")


def _split(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


def allowed_hosts() -> list[str]:
    """Host header values this server answers to — how it is addressed."""
    names = _split("REPORT_ALLOWED_HOSTS", "127.0.0.1,localhost")
    hosts = []
    for name in names:
        hosts.append(name)
        # Only append our port to a bare hostname; an entry that already names
        # a port is taken as written.
        if ":" not in name:
            hosts.append(f"{name}:{PORT}")
    return hosts


def allowed_origins() -> list[str]:
    """Web pages permitted to drive this server.

    Kept separate from the host list, because for a browser client the two are
    different things: the Host is this server's address, the Origin is the page
    driving it. A web UI served from :8080 sends `Origin: http://127.0.0.1:8080`
    — a port this server never listens on, so deriving origins from the host
    list rejects exactly the client that needs them.

    Empty by default. Nothing here is needed for a client that speaks HTTP
    directly rather than through a browser, and every entry is a page that may
    read the warehouse, so it stays opt-in.
    """
    return _split("REPORT_ALLOWED_ORIGINS")


def build_app(origins: list[str]):
    app = server.streamable_http_app(
        streamable_http_path=PATH,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=allowed_hosts(),
            allowed_origins=origins,
        ),
        host=HOST,
    )
    if origins:
        # The allow-list above decides who may call; this tells the browser so
        # its preflight passes. mcp-session-id has to be readable by the client
        # or it cannot hold a session across requests.
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
            allow_headers=["*"],
            expose_headers=["mcp-session-id"],
        )
    return app


def main() -> int:
    origins = allowed_origins()

    print(f"sql-report-mcp on http://{HOST}:{PORT}{PATH}", file=sys.stderr)
    print(f"  project {bq.PROJECT}", file=sys.stderr)
    print(f"  Host allow-list:   {', '.join(allowed_hosts())}", file=sys.stderr)
    print(
        "  Origin allow-list: "
        + (", ".join(origins) if origins else "(none — browser clients will be refused)"),
        file=sys.stderr,
    )

    uvicorn.run(build_app(origins), host=HOST, port=PORT, log_level="info")
    return 0


if __name__ == "__main__":
    sys.exit(main())
