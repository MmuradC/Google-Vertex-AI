"""A bearer token for the Google-managed MCP endpoints that does not go stale.

`examples/migration-assistant/assistant.py` takes the token once at startup and
reuses the header dict for the life of the process. That is fine for a script
that runs for a minute; a chat server that stays up all day starts getting 401s
about an hour in, and the failure looks like the MCP server breaking rather than
the credential expiring.

`create_mcp_http_client` accepts an `httpx2.Auth`, which is consulted per
request — so the refresh happens where it belongs instead of on a timer.
"""

from __future__ import annotations

import asyncio
import datetime as dt

import google.auth
import httpx2
from google.auth.transport.requests import Request

SCOPES = ["https://www.googleapis.com/auth/cloud-platform"]

# Refresh this far before expiry rather than after it, so a request never
# carries a token that dies in flight.
SKEW = dt.timedelta(minutes=5)


class GoogleAdcAuth(httpx2.Auth):
    """Application Default Credentials, refreshed on demand."""

    requires_request_body = False

    def __init__(self, project: str, scopes: list[str] | None = None):
        self._credentials, _ = google.auth.default(scopes=scopes or SCOPES)
        self._project = project
        self._lock = asyncio.Lock()

    def sync_auth_flow(self, request):
        # httpx2.Auth declares both; this client only ever runs async.
        raise RuntimeError("GoogleAdcAuth is async-only")

    async def async_auth_flow(self, request):
        await self._ensure_fresh()
        request.headers["Authorization"] = f"Bearer {self._credentials.token}"
        # The managed endpoints bill and authorise against this project.
        request.headers.setdefault("x-goog-user-project", self._project)
        yield request

    def _is_fresh(self) -> bool:
        if not self._credentials.token:
            return False
        expiry = getattr(self._credentials, "expiry", None)
        if expiry is None:
            return bool(self._credentials.valid)
        # google-auth stores a naive UTC expiry.
        return dt.datetime.utcnow() + SKEW < expiry

    async def _ensure_fresh(self) -> None:
        if self._is_fresh():
            return
        async with self._lock:
            if self._is_fresh():  # another request may have refreshed it
                return
            # credentials.refresh() is blocking network I/O.
            await asyncio.to_thread(self._credentials.refresh, Request())
